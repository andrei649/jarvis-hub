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
from agents.core import integrations_catalog  # noqa: E402
from agents.core.security import quarantine  # noqa: E402
from agents.core.skills import hermes_catalog, importer, source_preview, taps  # noqa: E402
from tests.test_h349_skill_provenance_pin import ADMIN, hub  # noqa: E402,F401
from tests.test_hermes_skill_catalog import owner  # noqa: E402,F401

VENDOR = repo_root / "agents" / "vendor" / "hermes"
CATALOG = {row["slug"]: row for row in json.loads((VENDOR / "SKILLS_CATALOG.json").read_text(encoding="utf-8"))["skills"]}
PINNED = {entry.slug: entry for entry in importer._load_hermes_pin().skills}
OFFICE = ("docx", "pdf", "powerpoint", "xlsx")            # refused by the owner on 2026-09-01
HELD = json.loads((repo_root / "agents/core/skills/hermes_selection.json").read_text(encoding="utf-8"))


def test_each_skill_of_both_pins_has_exactly_one_decision_and_a_reason():
    named = Counter(slug for decided in hermes_catalog.DECISIONS for slugs in HELD[decided].values() for slug in slugs)
    assert named.keys() == CATALOG.keys() | PINNED.keys() | set(OFFICE)
    assert [slug for slug, times in named.items() if times > 1] == []
    assert all(re.fullmatch(r"[A-Z].{10,}\.", why) for decided in hermes_catalog.DECISIONS for why in HELD[decided])
    assert set(HELD) == {"format", "decided", *hermes_catalog.DECISIONS}


def test_what_is_offered_can_be_installed_and_what_is_recommended_reaches_the_model():
    for slug, (decided, why) in hermes_catalog.selection().items():
        row = CATALOG.get(slug)
        if decided != "excluded":                        # with code: tests/test_h336_catalog_packages.py
            assert row["kind"] == "instruction" or "carries programs" in why, slug
        if decided == "recommended":                     # nothing more is needed for it to work
            assert row["kind"] == "instruction", slug
            assert not (row["injection_flags"] or row["required_env"] or row["required_credential_files"]), slug
            assert set(row["platforms"]) == {"linux", "macos", "windows"}, slug
        if why.startswith("The owner refused"):
            assert slug in hermes_catalog.REFUSED_BY_OWNER == frozenset(OFFICE) and (row is None or slug == "pdf")
        elif "carries programs" in why:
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


def test_every_text_of_the_older_pin_says_a_license_nerva_may_take():
    """The texts are not in the repository: scripts/scan_hermes_pin.py --write reads each one, checked
    against its pinned digest, and keeps the license it names."""
    record = json.loads((repo_root / "tests/fixtures/hermes_pin_scan.json").read_text(encoding="utf-8"))
    pin = importer._load_hermes_pin()
    assert record["commit"] == pin.commit and set(record["licenses"]) == {"MIT", "Apache-2.0"}
    assert sorted(slug for slugs in record["licenses"].values() for slug in slugs) == sorted(PINNED)
    for slug in record["licenses"]["Apache-2.0"]:        # the two texts of a skill agree on its license
        assert CATALOG[slug]["license"] == "Apache-2.0" or hermes_catalog.decision(slug)[0] == "excluded", slug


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
    # The library of the first comparison: 58 core and 137 optional procedures of the older release.
    tiers = Counter(entry.tier for entry in PINNED.values())
    assert (tiers["bundled"] + len(OFFICE), tiers["optional"] + len({"blogwatcher"} - PINNED.keys())) == (58, 137)
    assert not PINNED.keys() & {*OFFICE, "blogwatcher"} and hermes_catalog.decision("blogwatcher")[1]
    assert "58 core are the 54" in guide and "137 optional the 136" in guide
    left = [slug for slug, row in CATALOG.items() if row["kind"] == "instruction" and hermes_catalog.decision(slug)[0] == "excluded"]
    assert f"installable except the {len(left)} left out by decision" in guide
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
    for source, status, words in (("hermes-catalog", 422, "The owner refused it on 2026-09-01"),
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


def test_the_search_the_preview_and_the_counts_say_what_an_install_would_do(owner, monkeypatch):  # noqa: F811
    asked = owner.client.get("/api/skills/taps/search?limit=100&q=sherlock", headers=ADMIN).json()["results"]
    monkeypatch.setattr(taps, "SEARCH_LIMIT", 1000)      # the whole of both in one answer
    everything = taps.search("", limit=1000)["results"]
    assert len(asked) == 2 and all(row in everything for row in asked)
    rows = {(row["tap"], row["slug"]): row for row in everything}
    assert {slug for tap, slug in rows if tap == "hermes"} == PINNED.keys()
    assert {slug for tap, slug in rows if tap == "hermes-catalog"} == CATALOG.keys()
    for (tap, slug), row in rows.items():
        decided, why = (hermes_catalog.pin_decision if tap == "hermes" else hermes_catalog.decision)(slug)
        assert row["installable"] is (decided != "excluded"), (tap, slug)
        assert row["reason"] == ("" if row["installable"] else why), (tap, slug)
    view = owner.client.post("/api/skills/taps/preview", json={"tap": "hermes-catalog", "skill": "pinggy-tunnel"},
                             headers=ADMIN).json()
    assert (view["installable"], view["reason"]) == (False, hermes_catalog.decision("pinggy-tunnel")[1])
    offered = sum(decided != "excluded" for decided, _why in map(hermes_catalog.decision, CATALOG))
    assert integrations_catalog.skills_summary()["installable"] == offered == 113 + 39
    # The older pin copies no program, so it does not offer what carries one.
    assert rows[("hermes-catalog", "arxiv")]["installable"] and "hermes-catalog" in rows[("hermes", "arxiv")]["reason"]


def test_what_the_owner_refused_is_not_taken_from_that_repository_by_another_door(owner, monkeypatch):  # noqa: F811
    monkeypatch.setattr(owner.orch.skill_importer, "import_from_github",
                        lambda *_a, **_k: pytest.fail("the importer was asked"), raising=False)
    for repo in ("NousResearch/hermes-agent", "nousresearch/Hermes-Agent", "NousResearch/hermes-agent.git"):
        for folder in OFFICE:
            pin = {"repo": repo, "commit": "a" * 40, "entry_path": f"skills/productivity/{folder}/SKILL.md",
                   "content_sha256": "b" * 64, "references": []}
            reply = owner.client.post("/skills/import", json={"source": repo, "skill": "my-office", "pin": pin},
                                      headers=ADMIN)
            assert reply.status_code == 422 and reply.json()["reason"] == "excluded", reply.text
            assert "2026-09-01" in reply.json()["error"]
    raw = "https://raw.githubusercontent.com/"
    for address in (f"{raw}acme/skills/main/skills/docx/SKILL.md",                 # anyone else's is their own
                    f"{raw}NousResearch/hermes-agent/{'a' * 40}/optional-skills/research/arxiv/SKILL.md",
                    f"{raw}NousResearch/hermes-agent-pdf/main/pdf/SKILL.md"):
        assert hermes_catalog.refused_by_owner(address) == "", address


def test_a_source_of_that_repository_lists_a_refused_skill_as_refused(owner, monkeypatch, tmp_path):  # noqa: F811
    entry = {"slug": "docx", "description": "Word files", "entry_path": "skills/productivity/docx/SKILL.md",
             "content_sha256": "b" * 64, "references": []}
    data = {"taps": [{"id": "nousresearch--hermes-agent", "repo": "NousResearch/hermes-agent", "commit": "a" * 40,
                      "path": "skills/productivity", "trust": "trusted", "status": "active", "index": [entry]}]}
    monkeypatch.setattr(taps, "_read", lambda: data)
    row, = owner.client.get("/api/skills/taps/search?q=docx&tap=nousresearch--hermes-agent", headers=ADMIN).json()["results"]
    assert row["installable"] is False and "2026-09-01" in row["reason"]
    located = source_preview.locate("nousresearch--hermes-agent", "docx")
    assert located.installable is False and "2026-09-01" in located.reason
    # The same skill as skills.sh lists it: another name for the source, the same file.
    monkeypatch.setattr(owner.orch.skill_importer, "import_from_site",
                        lambda *_a, **_k: pytest.fail("the importer was asked"), raising=False)
    ident = "nousresearch--hermes-agent--docx"
    address = f"https://raw.githubusercontent.com/nousresearch/hermes-agent/{'a' * 40}/skills/productivity/docx/SKILL.md"
    data["taps"] = [{"id": ident, "kind": "skills.sh", "origin": "https://skills.sh/nousresearch/hermes-agent/docx",
                     "repo": None, "snapshot": "c" * 64, "version": "", "trust": "community", "status": "active",
                     "index": [{**entry, "entry_path": "skills/docx/SKILL.md", "urls": {"skills/docx/SKILL.md": address}}]}]
    row, = owner.client.get(f"/api/skills/taps/search?q=docx&tap={ident}", headers=ADMIN).json()["results"]
    assert row["installable"] is False and "2026-09-01" in row["reason"]
    assert source_preview.locate(ident, "docx").installable is False
    reply = owner.client.post("/api/skills/taps/install", json={"tap": ident, "skill": "docx"}, headers=ADMIN)
    assert reply.status_code == 422 and reply.json()["reason"] == "excluded", reply.text


def test_the_command_counts_and_filters_by_what_is_offered(owner):  # noqa: F811
    class Client:
        def get(self, path):
            return owner.client.get(path, headers=ADMIN).json()

    def said(*words):
        out = io.StringIO()
        ctx = nerva.Context(environ={}, out=out, err=io.StringIO(), client_factory=lambda _env: Client())
        assert nerva.main(["skills", "catalog", *words], context=ctx) == 0
        return out.getvalue()

    assert "113 installable, 39 with code that waits for your review, 33 not offered" in said()
    assert json.loads(said("--kind", "excluded", "--json"))["matched"] == 33
    assert json.loads(said("--kind", "upstream_only", "--json"))["matched"] == 39
    offered = json.loads(said("--kind", "instruction", "--json"))
    assert offered["matched"] == 113 and all(row["installable"] for row in offered["skills"])


def test_an_excluded_skill_that_is_already_installed_can_still_be_repaired(owner, monkeypatch):  # noqa: F811
    slug = "pinggy-tunnel"
    with monkeypatch.context() as before:                # installed while it was still offered
        before.setattr(hermes_catalog, "decision", lambda _slug: ("available", ""))
        assert owner.client.post("/api/skills/catalog/install", json={"skill": slug}, headers=ADMIN).status_code == 200
    (owner.home / slug / "SKILL.md").unlink()
    row = next(row for row in owner.client.get("/skills/imported", headers=ADMIN).json()["hermes_catalog"]["skills"]
               if row["slug"] == slug)
    assert row["installed_commit"] and row["installable"] is False
    reply = owner.client.post("/api/skills/catalog/install", json={"skill": slug, "repair": True}, headers=ADMIN)
    assert reply.status_code == 200 and reply.json()["restored"] == ["SKILL.md"], reply.text


def test_the_page_of_an_excluded_skill_says_so_and_does_not_send_the_owner_to_import_it():
    pages = repo_root / "docs/hermes/catalog"
    index = (pages / "README.md").read_text(encoding="utf-8")
    for slug in PINNED:
        decided, why = hermes_catalog.pin_decision(slug)
        page = (pages / f"{slug}.md").read_text(encoding="utf-8")
        assert ("request import" in page) is (decided != "excluded") and (why in page or decided != "excluded"), slug
        assert re.search(rf"^\| \[`{re.escape(slug)}`\].*\| {decided} \|$", index, re.M), slug
