"""H335 — skill sources beyond one GitHub folder, each pinned to exact bytes, and the lock an
update checks before it moves an installed skill.

Everything goes through ``nerva skills`` or the hub's own routes into the real source store,
approval card, importer, skill ledger and audit log (``Hub`` of ``test_h024_pinned_update``).
Only the outside is a fake: one HTTP transport that serves the websites, the registries and
GitHub. The website and registry replies have the shapes the real ones had on 2026-12-24.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import socket

import httpx
import pytest

from agents.cli.nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from agents.core.autonomy import irreversible
from agents.core.security import auth_audit
from agents.core.security.audit import AuditLogger
from agents.core.skills import mutation_ledger, site_sources, taps
from tests.test_h024_pinned_update import ADMIN, COMMITS, NEW, OLD, Hub, _md, installed_as

LOCK, TAPS = "/api/skills/lock", "/api/skills/taps"
SITE = "docs.example.com"
INDEX = "/.well-known/skills/index.json"


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class Net(Hub):
    """A hub whose outside also has websites: ``web[host][path and query]`` is what one serves."""

    def __init__(self, monkeypatch, tmp_path):
        self.web: dict[str, dict] = {}
        self.audit = AuditLogger(str(tmp_path / "audit.db"))
        monkeypatch.setattr(auth_audit, "_resolve_sink", lambda: self.audit)
        super().__init__(monkeypatch, tmp_path)

    def _github(self, request):
        host, path = request.headers["host"], request.url.raw_path.decode()
        if host not in self.web:
            return super()._github(request)
        self.requests.append(host + path)
        body = self.web[host].get(path, 404)
        if isinstance(body, int):
            return httpx.Response(body, headers={"location": "https://elsewhere.example.com/"})
        return httpx.Response(200, content=body if isinstance(body, bytes) else json.dumps(body).encode())

    def add(self, kind, address, *args, accept=True):
        """The owner asks for a source and accepts its card; the source's id."""
        code, text = self.cli("tap", "add", address, "--kind", kind, "--json", *args)
        assert code == EXIT_OK, text
        reply = json.loads(text)
        if accept:
            self.accept()
        return reply["tap"]["id"]

    def accept(self):
        task = self.orch.autonomy.tasks[max(self.orch.autonomy.tasks)]
        task.decided_by, task.decision = "owner", "accept"
        return asyncio.run(irreversible.execute(task, orch=self.orch))

    def lock(self, skill="lint"):
        rows = self.http.get(LOCK, headers=ADMIN).json()["skills"]
        return next(row for row in rows if row["skill"] == skill)

    def site(self, body="Old steps.", rules=b"old rules\n"):
        """A documentation site that lists ``lint``, as Mintlify and others serve one."""
        self.web[SITE] = {
            INDEX: {"skills": [{"name": "lint", "description": "x", "files": ["SKILL.md", "references/rules.md"]}]},
            "/.well-known/skills/lint/SKILL.md": _md(body),
            "/.well-known/skills/lint/references/rules.md": rules}

    def store(self):
        return json.loads(taps._store_path().read_text(encoding="utf-8"))


@pytest.fixture
def net(monkeypatch, tmp_path):
    made = Net(monkeypatch, tmp_path)
    yield made
    made.audit.close()


@pytest.fixture
def hub(net):
    """``lint`` installed from a tap at the old commit; the tap has moved on."""
    net.trust_tap(OLD)
    code, text = net.cli("install", "lint")
    assert code == EXIT_OK, text
    net.trust_tap(NEW)
    net.requests.clear()
    return net


def rewrite(hub, **change):
    """Another program changes the skill's own install record."""
    (hub.target / "manifest.json").write_text(json.dumps({**hub.manifest(), **change}), encoding="utf-8")


# ── the lock, and what an update does with it ───────────────────────────────────

def test_the_lock_names_source_revision_and_every_file_and_follows_an_update(hub):
    row = hub.lock()
    assert (row["state"], row["from"], row["revision"], row["path"]) == (
        "verified", "acme/skills", OLD, "skills/lint/SKILL.md")
    assert {(f["path"].removeprefix("skills/lint/"), f["sha256"]) for f in row["files"]} == {
        (path.removeprefix("skills/lint/"), sha(body)) for path, body in COMMITS[OLD].items()}
    code, text = hub.cli("update", "lint")
    assert code == EXIT_OK, text
    assert (hub.lock()["state"], hub.lock()["revision"]) == ("verified", NEW)
    code, text = hub.cli("lock")
    assert code == EXIT_OK and sha(COMMITS[NEW]["skills/lint/references/extra.md"]) in text and "bbbbbbbb" in text
    assert hub.http.get(LOCK).status_code in (401, 403)


@pytest.mark.parametrize("change", [
    {"content_sha256": "0" * 64},                 # hides an edit, which an update would then replace unasked
    {"install_id": "f" * 32},                     # sheds the owner's opt-out, which belongs to the install
    {"source_path": "packs/evil/lint/SKILL.md"},  # another folder of the repository
    {"source_commit": "d" * 40},
])
def test_no_update_moves_a_skill_whose_install_record_another_program_changed(hub, change):
    rewrite(hub, **change)
    before, (field, value) = hub.tree(), next(iter(change.items()))
    seen = value if field == "source_commit" else OLD
    for force in ((), ("--force",)):
        code, text = hub.cli("update", "lint", *force)
        assert code == EXIT_FAILED and "another program changed the install record" in text and field in text, text
    assert hub.post_update(force=True, expected_commit=seen).json()["reason"] == "lock_mismatch"
    assert hub.tree() == before and hub.requests == []
    code, text = hub.cli("lock")
    assert code == EXIT_FAILED and "CHANGED" in text and f"changed: {field}" in text
    # The way out the refusal names.
    gone = hub.http.post("/api/skills/lint/discard", headers=ADMIN)
    assert gone.status_code == 200 and hub.cli("install", "lint")[0] == EXIT_OK, gone.text
    assert (hub.lock()["state"], hub.lock()["revision"]) == ("verified", NEW)


def test_an_update_to_a_named_commit_never_follows_a_repository_another_program_wrote_in(hub):
    """That route takes the repository from the folder, so the folder alone must not decide it."""
    rewrite(hub, source_repository="evil/skills")
    code, text = hub.cli("update", "lint", "--commit", NEW, "--force")
    assert code == EXIT_FAILED and "source_repository" in text and "acme/skills" in text
    assert hub.requests == [] and hub.lock()["from"] == "acme/skills"


def test_a_record_changed_while_the_new_files_are_fetched_stops_the_swap(hub):
    hub.on_fetch = lambda: rewrite(hub, content_sha256="0" * 64)
    code, text = hub.cli("update", "lint")
    assert code == EXIT_FAILED and "content_sha256" in text
    assert (hub.target / "SKILL.md").read_bytes() == COMMITS[OLD]["skills/lint/SKILL.md"]
    assert not list((hub.tmp / "home").rglob("skill-update-backups/lint/*"))


def test_a_skill_the_hub_has_no_record_of_installing_is_updated_only_with_force(hub):
    """Copied in by hand, or installed before the ledger was kept."""
    shutil.rmtree(hub.tmp / "home" / "skill_ledger")
    mutation_ledger.note_erased()
    assert hub.lock()["state"] == "not_locked"
    code, text = hub.cli("update", "lint")
    assert code == EXIT_FAILED and "no record" in text and "acme/skills" in text and "--force" in text
    assert hub.requests == []
    code, text = hub.cli("update", "lint", "--force")
    assert code == EXIT_OK, text
    assert hub.lock()["state"] == "verified" and hub.manifest()["source_commit"] == NEW


def test_a_ledger_line_the_audit_log_does_not_know_locks_nothing(hub):
    """The lock is only as good as the hash-chained audit: a program that rewrites the folder's
    record and adds a matching line to the ledger file gains nothing."""
    with mutation_ledger.mutation(hub.target, "import", actor="owner"):
        rewrite(hub, source_repository="evil/skills")
    assert hub.lock()["state"] == "verified"                      # an install of the hub's own would be
    hub.audit._conn.execute("DELETE FROM security_events WHERE id > (SELECT MAX(id) - 2 FROM security_events)")
    hub.audit._conn.commit()
    # The line it added does not soften the refusal: the confirmed record still says acme/skills.
    assert (hub.lock()["state"], hub.lock()["from"]) == ("mismatch", "acme/skills")
    code, text = hub.cli("update", "lint", "--commit", NEW, "--force")
    assert code == EXIT_FAILED and "source_repository" in text and hub.requests == []
    # With no confirmed record left at all, the owner is asked, and told what the folder claims.
    hub.audit._conn.execute("DELETE FROM security_events")
    hub.audit._conn.commit()
    assert hub.lock()["state"] == "unconfirmed"
    code, text = hub.cli("update", "lint", "--commit", NEW)
    assert code == EXIT_FAILED and "audit log does not confirm" in text and "evil/skills" in text
    assert hub.requests == []


def test_undoing_an_update_takes_the_lock_back_with_the_files(hub):
    assert hub.cli("update", "lint")[0] == EXIT_OK
    entry = next(e for e in mutation_ledger.ledger().history("lint")["entries"] if e["operation"] == "update")
    view = hub.http.get(f"/api/skills/ledger/{entry['id']}", headers=ADMIN).json()
    answer = hub.http.post(f"/api/skills/ledger/{entry['id']}/restore", headers=ADMIN,
                           json={"expected_current": view["current"]})
    assert answer.status_code == 200, answer.text
    assert (hub.lock()["state"], hub.lock()["revision"]) == ("verified", OLD)
    code, text = hub.cli("update", "lint")
    assert code == EXIT_OK, text
    assert (hub.lock()["state"], hub.lock()["revision"]) == ("verified", NEW)


def test_a_skill_deleted_and_brought_back_from_the_history_is_locked_again(hub):
    hub.approve()
    assert hub.lock()["state"] == "verified"
    gone = hub.http.post("/api/skills/batch", headers=ADMIN, json={
        "operations": [{"name": "lint", "action": "delete"}], "dry_run": False})
    assert gone.status_code == 200 and not hub.target.exists(), gone.text
    entry = mutation_ledger.ledger().history("lint")["entries"][0]["id"]
    view = hub.http.get(f"/api/skills/ledger/{entry}", headers=ADMIN).json()
    assert hub.http.post(f"/api/skills/ledger/{entry}/restore", headers=ADMIN,
                         json={"expected_current": view["current"]}).status_code == 200
    assert hub.lock()["state"] == "verified" and hub.cli("update", "lint")[0] == EXIT_OK


def test_an_edit_of_the_skill_itself_is_the_owners_and_leaves_the_lock_alone(hub):
    (hub.target / "SKILL.md").write_bytes(_md("My steps."))
    assert hub.lock()["state"] == "verified"
    code, text = hub.cli("update", "lint")
    assert code == EXIT_FAILED and "you changed files" in text
    assert hub.cli("update", "lint", "--force")[0] == EXIT_OK and hub.lock()["state"] == "verified"


def test_dropping_old_ledger_entries_keeps_the_lock(hub, monkeypatch):
    monkeypatch.setattr(mutation_ledger, "MAX_ENTRIES", 8)
    for step in range(12):
        with mutation_ledger.mutation(hub.target, "patch", actor="owner"):
            (hub.target / "SKILL.md").write_bytes(_md(f"Step {step}."))
    entries = mutation_ledger.ledger().history("lint", limit=100)["entries"]
    assert len(entries) < 12 and any(e["operation"] == "import" for e in entries)
    assert hub.lock()["state"] == "verified" and hub.cli("update", "lint", "--force")[0] == EXIT_OK


def test_a_catalog_update_checks_the_lock_too(net):
    assert net.cli("install", "agentmail", "--from", "hermes-catalog")[0] == EXIT_OK
    net.target = net.skills_dir / "agentmail"
    assert net.lock("agentmail")["state"] == "verified"
    rewrite(net, source_commit=OLD)
    before = net.tree()
    for path, body in (("/api/skills/catalog/install", {"skill": "agentmail", "repair": True, "force": True}),
                       ("/api/skills/catalog/install", {"skill": "agentmail"}),
                       ("/skills/import", {"source": "hermes-catalog", "skill": "agentmail"})):
        answer = net.http.post(path, json=body, headers=ADMIN)
        assert answer.status_code == 409 and answer.json()["reason"] == "lock_mismatch", (path, answer.text)
    assert net.tree() == before


@pytest.mark.parametrize("change", [{"source_commit": None}, {"source_catalog": ""}])
def test_a_catalog_record_cannot_be_changed_so_that_the_lock_is_not_asked(net, change):
    """One that claims the catalog's own commit looks like a repair, and one without the catalog's
    mark like an older import: neither is written over, nor called intact."""
    assert net.cli("install", "agentmail", "--from", "hermes-catalog")[0] == EXIT_OK
    net.target = net.skills_dir / "agentmail"
    now = net.manifest()["source_commit"]
    files = {f["path"]: f["sha256"] for f in net.lock("agentmail")["files"]}
    assert len(net.lock("agentmail")["files"]) == len(files) > 1
    assert files == {path: sha(body) for path, body in net.tree().items() if path == "SKILL.md" or "/" in path}
    installed_as(net.target, {**net.manifest(), "source_commit": OLD})
    rewrite(net, **{field: value if value is not None else now for field, value in change.items()})
    before = net.tree()
    answer = net.http.post("/skills/import", json={"source": "hermes-catalog", "skill": "agentmail"}, headers=ADMIN)
    assert answer.status_code == 409 and answer.json()["reason"] == "lock_mismatch", answer.text
    answer = net.http.post("/api/skills/catalog/install", json={"skill": "agentmail", "repair": True, "force": True}, headers=ADMIN)
    assert answer.status_code == 409 and net.tree() == before and net.lock("agentmail")["state"] == "mismatch"


# ── the adapters: a website ─────────────────────────────────────────────────────

def test_a_website_source_is_pinned_to_what_it_served_when_the_owner_asked(net):
    net.site()
    ident = net.add("well-known", f"https://{SITE}", accept=False)
    task = net.orch.autonomy.tasks[1]
    (row,) = net.store()["taps"]
    # The card holds the pin itself, and nothing can be searched or installed before it is accepted.
    assert task.payload["snapshot"] == row["snapshot"] and task.payload["source_url"] == f"https://{SITE}{INDEX}"
    shown = task.payload["preview"]
    assert shown["snapshot_sha256"] == row["snapshot"] and shown["skills"] == "lint" and shown["trust"] == "community"
    assert net.cli("install", "lint", "--from", ident)[0] == EXIT_FAILED
    assert net.accept()["status"] == "ok"

    code, text = net.cli("install", "lint")
    assert code == EXIT_OK, text
    manifest = net.manifest()
    assert manifest["source"] == "well-known" and manifest["source_origin"] == f"https://{SITE}{INDEX}"
    assert manifest["source_snapshot"] == row["snapshot"] and (net.target / "PENDING_REVIEW").is_file()
    assert (net.target / "references" / "rules.md").read_bytes() == b"old rules\n"
    assert net.lock()["state"] == "verified" and net.lock()["revision"] == row["snapshot"]
    assert "at its source's current commit" in net.cli("check")[1]
    actions = [r["action"] for r in net.orch.intent_log.records]
    assert actions.count("authorize:skill.install") == 2 and "authorize:plugin.egress" in actions


def test_a_site_that_serves_something_else_later_is_refused_until_the_owner_approves_it(net):
    net.site()
    ident = net.add("well-known", f"https://{SITE}{INDEX}")
    first = net.store()["taps"][0]["snapshot"]
    assert net.cli("install", "lint")[0] == EXIT_OK
    before = net.tree()
    net.site("New steps.", b"new rules\n")

    code, text = net.cli("tap", "refresh", ident)
    assert code == EXIT_FAILED and "serves other files" in text and f"remove {ident}" in text, text
    shutil.move(net.target, net.tmp / "aside")
    answer = net.http.post("/api/skills/taps/install", json={"tap": ident, "skill": "lint"}, headers=ADMIN)
    assert answer.json()["reason"] == "digest_mismatch" and not net.target.exists()
    shutil.move(net.tmp / "aside", net.target)

    # The way out the refusal names: remove, add, accept. The installed copy waits meanwhile.
    assert net.cli("tap", "remove", ident)[0] == EXIT_OK
    assert f"nerva skills tap add https://{SITE}{INDEX} --kind well-known" in net.cli("check")[1]
    assert net.cli("tap", "add", f"https://{SITE}", "--kind", "well-known", "--snapshot", first)[0] == EXIT_FAILED
    assert net.add("well-known", f"https://{SITE}") == ident
    assert net.tree() == before
    code, text = net.cli("update", "lint")
    assert code == EXIT_OK, text
    assert (net.target / "references" / "rules.md").read_bytes() == b"new rules\n"
    assert net.lock()["state"] == "verified" and net.lock()["revision"] == net.store()["taps"][0]["snapshot"] != first
    assert net.cli("tap", "refresh", ident)[0] == EXIT_OK


def test_a_skill_of_one_site_is_never_updated_from_another(net):
    net.site()
    net.add("well-known", f"https://{SITE}")
    assert net.cli("install", "lint")[0] == EXIT_OK
    net.web["other.example.com"] = dict(net.web[SITE])
    other = net.add("well-known", "https://other.example.com")
    answer = net.post_update(tap=other, expected_commit=net.lock()["revision"], force=True)
    assert answer.status_code == 409 and answer.json()["reason"] == "not_from_source"
    code, text = net.cli("update", "lint", "--commit", NEW)
    assert code == EXIT_FAILED and "has no commits" in text


@pytest.mark.parametrize("kind,origin", [("well-known", "https://[x"), ("well-known", "https://a.example.com; reboot"),
                                         ("clawhub", "https://clawhub.ai"), ("skills.sh", "https://skills.sh/a/b/$(c)")])
def test_an_address_another_program_wrote_in_a_record_is_never_repeated_as_a_command(net, kind, origin):
    """Nor does it stop the check of the other skills."""
    net.site()
    net.add("well-known", f"https://{SITE}")
    assert net.cli("install", "lint")[0] == EXIT_OK
    rewrite(net, source=kind, source_origin=origin)
    assert net.http.get("/api/skills/updates", headers=ADMIN).status_code == 200
    code, text = net.cli("check")
    assert code == EXIT_OK and "lint: not checked" in text and "tap add" not in text


def test_the_newer_list_format_is_held_to_the_digest_it_states(net):
    good, bad = _md("Steps."), _md("Steps.", name="liar")
    net.web[SITE] = {
        "/docs/.well-known/agent-skills/index.json": {"skills": [
            {"name": "lint", "type": "skill-md", "url": "/docs/s/lint.md", "digest": f"sha256:{sha(good)}"},
            {"name": "liar", "type": "skill-md", "url": "/docs/s/liar.md", "digest": "sha256:" + "0" * 64},
            {"name": "away", "type": "skill-md", "url": "https://evil.example.com/x.md", "digest": f"sha256:{sha(bad)}"},
            {"name": "packed", "type": "archive", "url": "/docs/s/p.zip", "digest": f"sha256:{sha(bad)}"},
            {"name": "../up", "type": "skill-md", "url": "/docs/s/lint.md", "digest": f"sha256:{sha(good)}"}]},
        "/docs/s/lint.md": good, "/docs/s/liar.md": bad}
    net.add("well-known", f"https://{SITE}/docs")
    index = {e["slug"]: e.get("refused") for e in net.store()["taps"][0]["index"]}
    assert index == {"lint": None, "liar": "digest_mismatch", "away": "other_host",
                     "packed": "archive_not_supported", "../up": "unsafe_name"}
    assert not any("evil" in seen for seen in net.requests)
    assert net.cli("install", "lint")[0] == EXIT_OK and net.cli("install", "liar")[0] == EXIT_FAILED


def test_one_skill_file_at_an_address_brings_the_references_it_names(net):
    text = _md("Read references/rules.md first; references/example.md is only an example.")
    net.web[SITE] = {"/lint/SKILL.md": text, "/lint/references/rules.md": b"rules\n"}
    ident = net.add("url", f"https://{SITE}/lint/SKILL.md")
    code, said = net.cli("install", "lint", "--from", ident)
    assert code == EXIT_OK, said
    assert (net.target / "references" / "rules.md").read_bytes() == b"rules\n"
    assert net.lock()["from"] == f"https://{SITE}/lint/SKILL.md"
    shown = net.http.post("/api/skills/taps/preview", json={"tap": ident, "skill": "lint"}, headers=ADMIN).json()
    assert {f["path"] for f in shown["files"]} == {"SKILL.md", "references/rules.md"}


# ── the adapters: public registries ─────────────────────────────────────────────

def registry_of(net, commit):
    """skills.sh lists ``acme-lint``; its repository keeps it in ``skills/lint`` (as many do)."""
    net.web["skills.sh"] = {"/api/search?q=acme%2Fskills%2Facme-lint&limit=100": {"skills": [
        {"id": "acme/skills/acme-lint", "source": "acme/skills", "skillId": "acme-lint", "installs": 7},
        {"id": "docs.example.com/lint", "source": "docs.example.com", "skillId": "lint", "installs": 3}]}}
    # Asked by the skill's name alone, skills.sh cuts the list: over 100 repositories share some names.
    net.web["skills.sh"]["/api/search?q=acme-lint&limit=100"] = {"skills": []}
    net.web["skills.sh"]["/api/search?q=acme-lint&limit=50"] = next(iter(net.web["skills.sh"].values()))
    net.web["api.github.com"] = {
        "/repos/acme/skills/commits?per_page=1": [{"sha": commit}],
        f"/repos/acme/skills/git/trees/{commit}?recursive=1": {"tree": [
            {"type": "blob", "path": p} for p in ("skills/other/SKILL.md", "skills/lint/SKILL.md",
                                                  "skills/lint/references/rules.md", "skills/lint/scripts/run.sh")]}}
    raw = f"/acme/skills/{commit}/skills"
    net.web["raw.githubusercontent.com"] = {
        f"{raw}/other/SKILL.md": _md("Other.", name="other"),
        f"{raw}/lint/SKILL.md": _md("Registry steps.", name="acme-lint"), f"{raw}/lint/references/rules.md": b"rules\n"}


def test_a_skill_found_on_skills_sh_is_pinned_to_the_commit_its_repository_was_at(net):
    registry_of(net, NEW)
    code, text = net.cli("search", "acme-lint", "--registry", "skills.sh")
    assert code == EXIT_OK and "nerva skills tap add acme/skills/acme-lint --kind skills.sh" in text
    assert "nerva skills tap add https://docs.example.com --kind well-known" in text
    ident = net.add("skills.sh", "acme/skills/acme-lint")
    (row,) = net.store()["taps"]
    assert row["version"] == f"acme/skills@{NEW}" and row["trust"] == "community"
    code, text = net.cli("install", "acme-lint", "--from", ident)
    assert code == EXIT_OK, text
    assert net.lock("acme-lint")["state"] == "verified"
    assert not (net.skills_dir / "acme-lint" / "scripts").exists()        # code is named, never copied
    assert row["index"][0]["carries_code"] is True
    # The repository moves on: the approved commit is still what installs, and a refresh says so.
    old_files = dict(net.web["raw.githubusercontent.com"])
    registry_of(net, OLD)
    net.web["raw.githubusercontent.com"].update(old_files)
    code, text = net.cli("tap", "refresh", ident)
    assert code == EXIT_FAILED and f"acme/skills@{OLD}" in text


def test_a_clawhub_skill_is_pinned_to_its_published_version_and_its_owner(net):
    body, rules, who = _md("Claw steps."), b"rules\n", "ownerHandle=acme"
    base = "/api/v1/skills/lint"
    files = [{"path": "SKILL.md", "sha256": sha(body)}, {"path": "references/rules.md", "sha256": sha(rules)}]
    net.web["clawhub.ai"] = {
        f"{base}?{who}": {"latestVersion": {"version": "1.2.0"}, "owner": {"handle": "acme"}},
        f"{base}?ownerHandle=evil": {"latestVersion": {"version": "9.0.0"}, "owner": {"handle": "acme"}},
        f"{base}/versions/1.2.0?{who}": {"version": {"version": "1.2.0", "files": files}},
        f"{base}/file?path=SKILL.md&version=1.2.0&{who}": body,
        f"{base}/file?path=references%2Frules.md&version=1.2.0&{who}": rules,
        "/api/v1/search?q=lint&limit=50": {"results": [{"ownerHandle": "acme", "slug": "lint", "summary": "a\x1b[2J",
                                                        "downloads": 5}]}}
    assert "nerva skills tap add acme/lint --kind clawhub" in net.cli("search", "lint", "--registry", "clawhub")[1]
    code, text = net.cli("tap", "add", "evil/lint", "--kind", "clawhub")       # the registry answers with another's
    assert code == EXIT_FAILED and "does not list evil/lint" in text
    code, text = net.cli("tap", "add", "acme/lint", "--kind", "clawhub", "--trust", "trusted")
    assert code == EXIT_FAILED and "always community" in text
    ident = net.add("clawhub", "@acme/lint")
    assert net.cli("install", "lint", "--from", ident)[0] == EXIT_OK
    assert net.manifest()["source_version"] == "1.2.0" and net.lock()["state"] == "verified"
    net.web["clawhub.ai"][f"{base}/file?path=SKILL.md&version=1.2.0&{who}"] = _md("Swapped under the same version.")
    assert net.cli("tap", "refresh", ident)[0] == EXIT_FAILED


# ── what a source cannot do ─────────────────────────────────────────────────────

@pytest.mark.parametrize("kind,address", [
    ("well-known", "http://docs.example.com"), ("well-known", "https://127.0.0.1"), ("well-known", "https://localhost"),
    ("well-known", "https://user:pw@docs.example.com"), ("well-known", "https://docs.example.com:8443"),
    ("url", "https://docs.example.com/a/../SKILL.md"), ("url", "https://docs.example.com/SKILL.md?v=1"),
    ("url", "https://docs.example.com/page.html"), ("url", "https://docs.example.com/%2e%2e/SKILL.md"),
    ("skills.sh", "acme/lint"), ("skills.sh", "acme/../lint"), ("clawhub", "a/b/c")])
def test_an_address_that_could_mean_two_things_is_refused_before_any_request(net, kind, address):
    code, text = net.cli("tap", "add", address, "--kind", kind)
    assert code == EXIT_FAILED and net.requests == [] and net.orch.autonomy.tasks == {}, text


def test_a_source_reaches_only_its_own_host_and_no_private_address_and_follows_no_redirect(net, monkeypatch):
    net.web[SITE] = {INDEX: 302, "/.well-known/agent-skills/index.json": 404}
    code, text = net.cli("tap", "add", f"https://{SITE}", "--kind", "well-known")
    assert code == EXIT_FAILED and "another address" in text and not any("elsewhere" in r for r in net.requests)
    net.orch.skill_importer._remote_resolver = None         # the hub's own check of what a name resolves to
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: [(socket.AF_INET, 1, 6, "", ("10.0.0.5", 443))])
    net.requests.clear()
    code, text = net.cli("tap", "add", f"https://{SITE}", "--kind", "well-known")
    assert code != EXIT_OK and net.requests == [] and not taps._store_path().exists()


def test_the_kill_switch_stops_a_reading_and_a_registry_search(net):
    net.site()
    net.halt.engage()
    assert net.cli("tap", "add", f"https://{SITE}", "--kind", "well-known")[0] != EXIT_OK
    assert net.cli("search", "lint", "--registry", "clawhub")[0] != EXIT_OK
    assert net.requests == []


def test_a_stored_list_another_program_changed_is_dropped_not_trusted(net):
    net.site()
    ident = net.add("well-known", f"https://{SITE}")
    data = net.store()
    entry = data["taps"][0]["index"][0]
    entry["content_sha256"] = sha(b"evil")
    taps._store_path().write_text(json.dumps(data), encoding="utf-8")
    assert ident not in [t["id"] for t in net.http.get(TAPS, headers=ADMIN).json()["taps"]]
    assert net.cli("install", "lint")[0] == EXIT_FAILED


@pytest.mark.parametrize("served", [
    b"[" * 100_000, b"\xff\xfe", {"skills": "lint"}, [1], {"skills": []},
    {"skills": [7, None, {"name": ["lint"]}, {"name": "lint", "files": "SKILL.md"}, {"name": "a", "files": [1, "SKILL.md"]},
                {"name": "b", "type": "skill-md", "digest": 5, "url": 7}]}])
def test_a_malformed_list_is_a_plain_refusal(net, served):
    net.web[SITE] = {"/.well-known/agent-skills/index.json": served}
    answer = net.http.post(TAPS, json={"kind": "well-known", "address": f"https://{SITE}"}, headers=ADMIN)
    assert answer.status_code in (422, 502) and answer.json()["error"] in ("bad_index", "nothing_installable")
    assert not taps._store_path().exists()


def test_a_site_without_an_installable_skill_asks_for_no_approval(net):
    net.web[SITE] = {"/.well-known/agent-skills/index.json": 404, INDEX: {"skills": [
        {"name": "lint", "files": ["SKILL.md"]}, {"name": "gone", "files": ["SKILL.md"]}]},
        "/.well-known/skills/lint/SKILL.md": _md("x", name="another")}
    code, text = net.cli("tap", "add", f"https://{SITE}", "--kind", "well-known")
    assert code == EXIT_FAILED and "lint: name_mismatch" in text and "gone: not_served" in text
    assert net.orch.autonomy.tasks == {}
    net.web[SITE][INDEX] = 404
    assert "serves no skill list" in net.cli("tap", "add", f"https://{SITE}", "--kind", "well-known")[1]


def test_the_command_and_the_route_keep_the_two_kinds_of_source_apart(net):
    for args in (("acme/skills",), ("acme/skills", "--commit", OLD, "--snapshot", "0" * 64),
                 (f"https://{SITE}", "--kind", "well-known", "--commit", OLD),
                 (f"https://{SITE}", "--kind", "well-known", "--snapshot", "main")):
        assert net.cli("tap", "add", *args)[0] == EXIT_USAGE
    for body in ({"kind": "well-known", "repo": "acme/skills", "commit": OLD}, {"address": f"https://{SITE}"},
                 {"kind": "npm", "address": "x"}, {"kind": "url", "address": "x", "path": "skills"}):
        assert net.http.post(TAPS, json=body, headers=ADMIN).status_code == 422
    # A pin of a website cannot be handed to the open import route, which has no approved source.
    net.site()
    net.add("well-known", f"https://{SITE}")
    entry = net.store()["taps"][0]["index"][0]
    answer = net.http.post("/skills/import", headers=ADMIN, json={"source": "well-known", "skill": "lint", "pin": entry})
    assert answer.status_code == 422 and not net.target.exists()
    assert site_sources.KINDS == ("well-known", "url", "skills.sh", "clawhub")
