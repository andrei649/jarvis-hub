"""H332: a pinned skill is scored again before an update replaces it.

The owner's ``nerva skills update`` runs against the hub's own routes (GitHub is a fake that
serves two commits of one tap). A dangerous new version leaves the installed one in use,
with ``--force`` and with a named commit too. Opting out of updates, opting back in and
putting a folder back after a cut-short swap move bytes that are on this machine already,
so they are not scored: the last test shows they bring in nothing new."""

from __future__ import annotations

import pytest

from agents.cli.nerva import EXIT_FAILED, EXIT_OK
from agents.core.skills import package_scan
from tests.test_h024_pinned_update import NEW, OLD, _md, hub, tree  # noqa: F401
from tests.test_h332_skill_package_scan import CAUTION, DANGER, _on_the_loop


@pytest.fixture
def scans(monkeypatch):
    real, seen = package_scan.attested_scan, []
    monkeypatch.setattr(package_scan, "attested_scan", lambda *a, **k: (seen.append(_on_the_loop()), real(*a, **k))[1])
    return seen


@pytest.mark.parametrize("args", [(), ("--force",), ("--commit", NEW)])
def test_a_dangerous_update_leaves_the_installed_version_in_use(hub, scans, args):  # noqa: F811
    hub.files[NEW]["skills/lint/references/extra.md"] = DANGER.encode()
    hub.trust_tap(NEW)                                         # its index names the new bytes
    before = tree(hub.skills_dir)
    code, text = hub.cli("update", "lint", *args)
    assert code == EXIT_FAILED and "references/extra.md line" in text and "straight into a shell" in text, text
    assert tree(hub.skills_dir) == before and hub.manifest()["source_commit"] == OLD
    assert hub.orch.skills.get_skill("lint").sandboxed is False
    assert scans == [False]
    # The refusal of the route itself carries the report.
    reply = hub.post_update(force=bool(args))
    assert reply.status_code == 403 and reply.json()["reason"] == "scan_dangerous", reply.text
    assert "supply-download-to-shell" in {finding["rule"] for finding in reply.json()["scan"]["findings"]}


@pytest.mark.parametrize("body,verdict", [("New steps.", "safe"), (CAUTION, "caution")])
def test_a_clean_or_doubtful_update_waits_for_the_owner_with_its_verdict(hub, scans, body, verdict):  # noqa: F811
    hub.files[NEW]["skills/lint/SKILL.md"] = _md(body)
    hub.trust_tap(NEW)
    code, text = hub.cli("update", "lint")
    assert code == EXIT_OK, text
    assert hub.manifest()["source_commit"] == NEW and "PENDING_REVIEW" in hub.tree() and scans == [False]
    assert hub.http.get("/api/skills/pending/lint", headers={"X-Admin-Token": "owner-test"}).json()["scan"]["verdict"] == verdict


def test_opting_out_and_in_changes_no_file_and_is_not_scored(hub, scans):  # noqa: F811
    before = tree(hub.skills_dir)
    assert hub.cli("opt-out", "lint")[0] == EXIT_OK and hub.cli("opt-in", "lint")[0] == EXIT_OK
    assert tree(hub.skills_dir) == before and scans == []
