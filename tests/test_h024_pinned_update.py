"""H024 — a pinned skill is updated in place, and the owner opts one skill out of updates by name.

Every test goes through the real ``nerva skills`` command and the real hub client into the
hub's own routes, tap store, importer, kernel gate, loader and approval registry. Only GitHub
is a fake: an HTTP transport that serves two commits of one tap.
"""

from __future__ import annotations

import asyncio
import email.message
import functools
import hashlib
import io
import json
import shutil
import urllib.error
import urllib.parse
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.cli import nerva
from agents.cli.client import HubClient
from agents.cli.nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE, Context, command_tree, main
from agents.core.autonomy import irreversible
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.security.capability import KillSwitch
from agents.core.skills import importer as importer_module
from agents.core.skills import loader as loader_module
from agents.core.skills import mutation_ledger, pinned_update
from agents.core.skills.approval import SkillApprovalStore
from agents.core.skills.importer import SkillImporter
from agents.core.skills.loader import SkillLoader
from agents.core.skills.usage import SkillUsageStore
from tests.test_g20_skills_distribution import _Audit, _Autonomy

OLD, NEW = "a" * 40, "b" * 40
REPO = "acme/skills"
ADMIN = {"X-Admin-Token": "owner-test"}


def _md(body: str, name="lint") -> bytes:
    return f"---\nname: {name}\ndescription: Checks a text.\n---\n\n# {name}\n\n{body}\n".encode()


COMMITS = {
    OLD: {"skills/lint/SKILL.md": _md("Old steps."), "skills/lint/references/rules.md": b"old rules\n",
          "skills/lint/references/gone.md": b"dropped later\n"},
    NEW: {"skills/lint/SKILL.md": _md("New steps."), "skills/lint/references/rules.md": b"new rules\n",
          "skills/lint/references/extra.md": b"added\n"},
}


#: The command's own parser, built once: building it is most of what a command costs here.
_parser = functools.cache(nerva.build_parser)


class Hub:
    """One hub over a temporary data root; ``restart()`` builds it again from disk."""

    def __init__(self, monkeypatch, tmp_path, skills_dir=None):
        self.monkeypatch, self.tmp = monkeypatch, tmp_path
        self.skills_dir = skills_dir or tmp_path / "owner-skills"
        self.target = self.skills_dir / "lint"
        self.files = {commit: dict(files) for commit, files in COMMITS.items()}
        self.requests: list[str] = []
        self.kinds: dict[str, str] = {}      # names GitHub lists as something else (a symlink)
        self.on_fetch = None
        (tmp_path / "shipped").mkdir()
        self.skills_dir.mkdir(parents=True)
        monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
        monkeypatch.setattr(loader_module, "SKILLS_DIR", tmp_path / "shipped")
        monkeypatch.setattr(loader_module, "_user_skills_dir", lambda: self.skills_dir)
        monkeypatch.setattr(loader_module, "_index_snapshot_path", lambda: tmp_path / "skills-index.json")
        monkeypatch.setattr(web, "ADMIN_TOKEN", "owner-test")
        monkeypatch.setattr(nerva, "build_parser", _parser)
        self.restart()

    def restart(self):
        store = SkillApprovalStore(self.tmp / "approvals.json")
        skills = SkillLoader(approval_store=store)
        usage = SkillUsageStore(self.tmp / "usage.json")
        skills.attach_usage(usage)
        self.halt = KillSwitch(self.tmp / "halt.json")
        self.orch = SimpleNamespace(
            skill_importer=SkillImporter(
                str(self.skills_dir), resolver=lambda host, **_kw: (["8.8.8.8"], None),
                transport_factory=lambda _target: httpx.MockTransport(self._github)),
            skills=skills, skill_usage=usage, autonomy=_Autonomy(), autonomy_policy=AutonomyPolicy(),
            kill_switch=self.halt, intent_log=_Audit(), capabilities=None)
        skills.discover()
        self.monkeypatch.setattr(web, "orch", self.orch)
        self.http = TestClient(web.app)

    def _github(self, request):
        path = request.url.path
        self.requests.append(path)
        if request.headers["host"] == "api.github.com" and "/contents/" in path:
            return self._listing(request.url.params["ref"], path.split("/contents/", 1)[1])
        if request.headers["host"] == "api.github.com":
            commit = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"tree": [{"type": "blob", "path": p} for p in self.files[commit]]})
        if self.on_fetch is not None:
            self.on_fetch()
        _owner, _repo, commit, rel = path.lstrip("/").split("/", 3)
        if rel not in self.files[commit]:
            return httpx.Response(404)
        return httpx.Response(200, content=self.files[commit][rel])

    def _listing(self, commit, folder):
        """GitHub's contents reply for one folder: its files and folders, one level deep."""
        inside = [p.removeprefix(f"{folder}/") for p in self.files.get(commit, {}) if p.startswith(f"{folder}/")]
        if not inside:
            return httpx.Response(404, json={"message": "Not Found"})
        kinds = {rel.split("/")[0]: "dir" if "/" in rel else "file" for rel in inside}
        return httpx.Response(200, json=[{"name": n, "path": f"{folder}/{n}", "type": self.kinds.get(n, kind)}
                                         for n, kind in kinds.items()])

    def _open(self, request, timeout=None):
        parts = urllib.parse.urlsplit(request.full_url)
        answer = self.http.request(request.get_method(), parts.path + (f"?{parts.query}" if parts.query else ""),
                                   content=request.data, headers=dict(request.header_items()))
        if answer.status_code >= 400:
            raise urllib.error.HTTPError(request.full_url, answer.status_code, "refused",
                                         email.message.Message(), io.BytesIO(answer.content))
        return io.BytesIO(answer.content)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        ctx = Context(environ={}, out=out, err=err, client_factory=lambda _env: HubClient(
            "http://127.0.0.1:8080", admin_token="owner-test", opener=self._open))
        return main(["skills", *args], context=ctx), out.getvalue() + err.getvalue()

    def trust_tap(self, commit, repo=REPO, path="skills", refresh=True):
        """The owner moves the tap to ``commit``: the approval card, then the index."""
        ident = repo.lower().replace("/", "--")
        if any(t["id"] == ident for t in self.http.get("/api/skills/taps", headers=ADMIN).json()["taps"]):
            assert self.cli("tap", "remove", repo)[0] == EXIT_OK
        code, text = self.cli("tap", "add", repo, "--commit", commit, "--path", path)
        assert code == EXIT_OK, text
        task = self.orch.autonomy.tasks[max(self.orch.autonomy.tasks)]
        task.decided_by, task.decision = "owner", "accept"
        assert asyncio.run(irreversible.execute(task, orch=self.orch))["status"] == "ok"
        if not refresh:
            return
        code, text = self.cli("tap", "refresh", repo)
        assert code == EXIT_OK, text

    def approve(self, name="lint"):
        fingerprint = self.orch.skills.pending_skill_fingerprint(name)
        answer = self.http.post(f"/api/skills/{name}/approve", json={"expected_fingerprint": fingerprint},
                                headers=ADMIN)
        assert answer.status_code == 200, answer.text

    def post_update(self, **body):
        return self.http.post("/api/skills/taps/install", headers=ADMIN, json={
            "tap": "acme--skills", "skill": "lint", "update": True, "expected_commit": OLD, **body})

    def tree(self):
        return tree(self.target)

    def manifest(self):
        return json.loads((self.target / "manifest.json").read_text(encoding="utf-8"))


def installed_as(target, record):
    """``record`` as an install that wrote it would have left it: in the folder and on the skill
    ledger, which is what an update checks it against (H335)."""
    with mutation_ledger.mutation(target, "import", actor="owner"):
        (target / "manifest.json").write_text(json.dumps(record), encoding="utf-8")


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def hub(monkeypatch, tmp_path):
    """A hub with ``lint`` installed at the old commit and approved; the tap has moved on."""
    made = Hub(monkeypatch, tmp_path)
    made.trust_tap(OLD)
    code, text = made.cli("install", "lint")
    assert code == EXIT_OK, text
    made.approve()
    assert made.orch.skills.get_skill("lint").sandboxed is False
    made.trust_tap(NEW)
    made.requests.clear()
    return made


# ── the in-place update ─────────────────────────────────────────────────────────

def test_update_moves_a_tap_skill_to_the_new_commit_in_place(hub):
    assert hub.http.post("/api/skills/pin", json={"skill": "lint", "pinned": True}, headers=ADMIN).status_code == 200
    before, install_id = hub.tree(), hub.manifest()["install_id"]
    assert "SKILL.sig" in before and "PENDING_REVIEW" not in before
    code, text = hub.cli("check")
    assert code == EXIT_OK and "lint" in text and "removing" not in text

    code, text = hub.cli("update", "lint")

    assert code == EXIT_OK, text
    assert "@aaaaaaaa -> @bbbbbbbb" in text and "review" in text
    after = hub.tree()
    assert after["SKILL.md"] == COMMITS[NEW]["skills/lint/SKILL.md"]
    assert after["references/rules.md"] == b"new rules\n" and after["references/extra.md"] == b"added\n"
    assert "references/gone.md" not in after
    manifest = hub.manifest()
    assert manifest["source_commit"] == NEW and manifest["install_id"] == install_id
    # The new bytes wait for the owner again: no signature, no approval, no registered trust.
    assert f"previous_commit={OLD}" in after["PENDING_REVIEW"].decode()
    assert "SKILL.sig" not in after and "OWNER_APPROVED_IN_PROCESS" not in after
    assert json.loads((hub.tmp / "approvals.json").read_text(encoding="utf-8"))["approvals"] == {}
    assert hub.orch.skills.get_skill("lint").sandboxed is True
    # The owner's pin against automation stays with the skill.
    assert hub.orch.skill_usage.is_pinned("lint")
    # The replaced folder is kept byte for byte, outside every skills folder.
    backups = list((hub.tmp / "home").rglob("skill-update-backups/lint/*"))
    assert len(backups) == 1 and tree(backups[0]) == before
    assert str(backups[0]) in text
    assert sorted(p.name for p in hub.skills_dir.iterdir()) == ["lint"]
    record = next(r for r in hub.orch.intent_log.records if r["action"] == "skill.update")
    assert record["metadata"]["previous_commit"] == OLD and record["metadata"]["commit"] == NEW
    assert [r["action"] for r in hub.orch.intent_log.records][-5:].count("authorize:skill.install") >= 1
    # It is current now, and the owner can approve what it became.
    assert "at its source's current commit" in hub.cli("check")[1]
    hub.approve()
    assert hub.orch.skills.get_skill("lint").sandboxed is False


def test_update_without_a_name_takes_every_skill_that_is_behind(hub):
    code, text = hub.cli("update", "--json")
    assert code == EXIT_OK, text
    (row,) = json.loads(text)["results"]
    assert row["skill"] == "lint" and row["result"] == "updated" and row["review_required"] is True
    assert row["previous_commit"] == OLD and row["commit"] == NEW
    assert hub.manifest()["source_commit"] == NEW


def test_the_built_in_import_pin_updates_in_place_too(monkeypatch, tmp_path):
    from agents.core.routers import skills as skills_router
    from agents.core.skills import taps
    from agents.core.skills.importer import _HermesPin, _HermesPinEntry

    hub = Hub(monkeypatch, tmp_path)

    def pin_at(commit):
        files = hub.files[commit]
        refs = tuple((p, hashlib.sha256(b).hexdigest()) for p, b in sorted(files.items()) if "references" in p)
        entry = _HermesPinEntry("lint", "skills/lint/SKILL.md",
                                hashlib.sha256(files["skills/lint/SKILL.md"]).hexdigest(), "bundled", refs)
        pin = _HermesPin(REPO, "v2026.8.31", commit, "c" * 40, (entry,))
        monkeypatch.setattr(skills_router, "_load_hermes_pin", lambda: pin)
        monkeypatch.setattr(taps, "_import_pin", lambda: pin)

    pin_at(OLD)
    code, text = hub.cli("install", "lint", "--from", "hermes")
    assert code == EXIT_OK, text
    pin_at(NEW)
    code, text = hub.cli("update", "lint")
    assert code == EXIT_OK, text
    assert hub.manifest()["source_commit"] == NEW and (hub.target / "PENDING_REVIEW").is_file()
    assert (hub.target / "SKILL.md").read_bytes() == COMMITS[NEW]["skills/lint/SKILL.md"]
    # A commit the owner names takes it off the pin: it then follows its repository.
    code, text = hub.cli("update", "lint", "--commit", OLD)
    assert code == EXIT_OK and hub.manifest()["source_commit"] == OLD, text
    assert "lint: not checked" in hub.cli("check")[1]


def _pin(files, commit, repo):
    digest = {path: hashlib.sha256(body).hexdigest() for path, body in files.items()}
    (entry,) = (path for path in files if path.endswith(("/SKILL.md", "/manifest.json")))
    return {"repo": repo, "commit": commit, "entry_path": entry, "content_sha256": digest.pop(entry),
            "references": [{"path": path, "content_sha256": value} for path, value in sorted(digest.items())]}


@pytest.mark.parametrize("source,repo,tap", [
    ("openclaw", "openclaw/skills", "openclaw/skills"),            # the import panel's built-in name
    ("Acme/Lint-Skills", "Acme/Lint-Skills", "acme/lint-skills"),  # GitHub names ignore case
    ("acme/hermes", "acme/hermes", "acme/hermes"),                 # not the built-in ``hermes`` pin
])
def test_a_skill_imported_with_a_pin_updates_from_the_tap_of_the_same_repository(monkeypatch, tmp_path, source,
                                                                                 repo, tap):
    hub = Hub(monkeypatch, tmp_path)
    answer = hub.http.post("/skills/import", headers=ADMIN, json={
        "source": source, "skill": "lint", "pin": _pin(COMMITS[OLD], OLD, repo)})
    assert answer.status_code == 200, answer.text
    before = hub.tree()
    # Without a tap of that repository the hub knows no newer commit; both commands say so.
    assert f"nerva skills tap add {repo} --commit" in hub.cli("check")[1]
    code, text = hub.cli("update", "lint")
    assert code == EXIT_USAGE and f"nerva skills tap add {repo} --commit" in text
    hub.trust_tap(NEW, repo=tap)
    code, text = hub.cli("check")
    assert code == EXIT_OK and tap.replace("/", "--") in text and "nerva skills update" in text, text
    code, text = hub.cli("update", "lint")
    assert code == EXIT_OK, text
    assert "@aaaaaaaa -> @bbbbbbbb" in text
    assert hub.manifest()["source_commit"] == NEW and (hub.target / "PENDING_REVIEW").is_file()
    assert (hub.target / "SKILL.md").read_bytes() == COMMITS[NEW]["skills/lint/SKILL.md"]
    (backup,) = (hub.tmp / "home").rglob("skill-update-backups/lint/*")
    assert tree(backup) == before
    text = hub.cli("check")[1]
    assert "at its source's current commit" in text and "tap add" not in text


# ── a pinned skill no tap can serve, or whose repository is no tap ──────────────

def _at(folder, files):
    """``files`` of ``skills/lint`` as they would lie in another folder of the repository."""
    return {path.replace("skills/lint", folder, 1): body for path, body in files.items()}


def _legacy(prompt):
    return json.dumps({"name": "lint", "description": "Checks a text.", "prompt": prompt}).encode()


_MANY = {f"skills/lint/references/r{n:02}.md": b"rule\n" for n in range(20)}
LAYOUTS = {
    "at the root": (_at("lint", COMMITS[OLD]), _at("lint", COMMITS[NEW])),
    "seven folders deep": (_at("a/b/c/d/e/f/lint", COMMITS[OLD]), _at("a/b/c/d/e/f/lint", COMMITS[NEW])),
    "twelve folders deep": (_at("a/b/c/d/e/f/g/h/i/j/k/lint", COMMITS[OLD]),
                            _at("a/b/c/d/e/f/g/h/i/j/k/lint", COMMITS[NEW])),
    "a legacy manifest": ({"skills/lint/manifest.json": _legacy("Old steps.")},
                          {"skills/lint/manifest.json": _legacy("New steps."),
                           "skills/lint/references/rules.md": b"new rules\n"}),
    "more references than a tap takes": ({**COMMITS[OLD], **_MANY}, {**COMMITS[NEW], **_MANY}),
}


def _imported(monkeypatch, tmp_path, layout):
    """A hub with ``lint`` imported by an explicit pin from one repository layout, and approved."""
    hub = Hub(monkeypatch, tmp_path)
    hub.files[OLD], hub.files[NEW] = (dict(files) for files in LAYOUTS[layout])
    answer = hub.http.post("/skills/import", headers=ADMIN, json={
        "source": REPO, "skill": "lint", "pin": _pin(hub.files[OLD], OLD, REPO)})
    assert answer.status_code == 200, answer.text
    hub.approve()
    hub.requests.clear()
    return hub


@pytest.mark.parametrize("layout", LAYOUTS)
def test_every_importable_layout_is_updated_in_place_to_a_named_commit(monkeypatch, tmp_path, layout):
    hub = _imported(monkeypatch, tmp_path, layout)
    before, install_id = hub.tree(), hub.manifest()["install_id"]
    # Nothing says "current" about a skill the hub cannot compare, and what is suggested works.
    for args in (("check",), ("update",)):
        code, text = hub.cli(*args)
        assert code == EXIT_OK and "lint: not checked" in text and "every installed" not in text, text
        assert "nerva skills update lint --commit <sha>" in text
        tap_path = text.split("--path ")[1].split()[0] if "tap add" in text else None
        assert tap_path == ("skills" if layout.startswith("more") else None)
    assert json.loads(hub.cli("update", "--json")[1]) == {"results": [], "failed": 0, "without_source": ["lint"]}
    code, text = hub.cli("update", "lint")
    assert code == EXIT_USAGE and "--commit <sha>" in text

    code, text = hub.cli("update", "lint", "--commit", NEW)

    assert code == EXIT_OK, text
    assert "@aaaaaaaa -> @bbbbbbbb" in text and "review" in text
    assert b"New steps." in hub.tree()["SKILL.md"] and hub.tree()["references/rules.md"] == b"new rules\n"
    assert "references/gone.md" not in hub.tree()
    manifest = hub.manifest()
    assert manifest["source_commit"] == NEW and manifest["install_id"] == install_id
    assert (hub.target / "PENDING_REVIEW").is_file() and "SKILL.sig" not in hub.tree()
    assert hub.orch.skills.get_skill("lint").sandboxed is True
    (backup,) = (hub.tmp / "home").rglob("skill-update-backups/lint/*")
    assert tree(backup) == before
    # The same command takes it back to the exact bytes of the old commit.
    code, text = hub.cli("update", "lint", "--commit", OLD)
    assert code == EXIT_OK, text
    records = {"manifest.json", "SKILL.sig", "PENDING_REVIEW"}
    assert ({k: v for k, v in hub.tree().items() if k not in records}
            == {k: v for k, v in before.items() if k not in records})


@pytest.mark.parametrize("layout", ["at the root", "a legacy manifest", "more references than a tap takes"])
def test_when_the_tap_cannot_deliver_the_skill_the_refusal_names_a_command_that_does(monkeypatch, tmp_path, layout):
    hub = _imported(monkeypatch, tmp_path, layout)
    hub.trust_tap(NEW)
    code, text = hub.cli("check")
    assert code == EXIT_OK and "@aaaaaaaa -> @bbbbbbbb" in text and "every installed" not in text, text
    for args in (("update",), ("update", "lint")):
        code, text = hub.cli(*args)
        assert code == EXIT_FAILED and f"nerva skills update lint --commit {NEW}" in text, text
    assert hub.manifest()["source_commit"] == OLD
    code, text = hub.cli("update", "lint", "--commit", NEW)
    assert code == EXIT_OK and "every installed pinned skill" in hub.cli("check")[1], text


def test_a_tap_that_was_not_read_yet_is_not_said_to_have_dropped_the_skill(hub):
    hub.trust_tap(NEW, refresh=False)
    code, text = hub.cli("check")
    assert code == EXIT_OK and "nerva skills tap refresh acme--skills" in text
    for args in (("update",), ("update", "lint")):
        code, text = hub.cli(*args)
        assert code == EXIT_FAILED and "nerva skills tap refresh acme--skills" in text, text
        assert "no longer" not in text
    assert hub.cli("tap", "refresh", "acme--skills")[0] == EXIT_OK
    assert hub.cli("update", "lint")[0] == EXIT_OK


def test_a_sweep_names_what_it_could_not_check_beside_what_it_updated(hub):
    files = {"tools/fmt/SKILL.md": _md("Old steps.", name="fmt")}
    hub.files[OLD] = {**hub.files[OLD], **files}
    answer = hub.http.post("/skills/import", headers=ADMIN, json={
        "source": "other/tools", "skill": "fmt", "pin": _pin(files, OLD, "other/tools")})
    assert answer.status_code == 200, answer.text
    code, text = hub.cli("update")
    assert code == EXIT_OK and "lint: updated" in text and "fmt: not checked" in text, text
    code, text = hub.cli("update")
    assert "every other installed pinned skill is at its source's current commit" in text


def test_an_update_to_a_named_commit_passes_the_same_refusals(hub):
    before = hub.tree()
    body = {"skill": "lint", "commit": NEW, "expected_commit": OLD}
    route = "/api/skills/imported/update"
    assert hub.http.post(route, json=body).status_code in (401, 403)
    for bad in ({"commit": "main"}, {"skill": "../lint"}, {"expected_commit": None}, {"force": "yes"},
                {"folder": "../lint"}, {"folder": "skills/other"}):
        assert hub.http.post(route, json={**body, **bad}, headers=ADMIN).status_code == 422, bad
    assert hub.http.post(route, json={**body, "expected_commit": "d" * 40}, headers=ADMIN).json()["reason"] \
        == "changed_since_check"
    assert hub.http.post(route, json={**body, "skill": "nothing"}, headers=ADMIN).status_code == 404
    same = hub.http.post(route, json={**body, "commit": OLD}, headers=ADMIN)
    assert same.status_code == 200 and same.json()["status"] == "current"
    for args in (("update", "--commit", NEW), ("update", "lint", "other", "--commit", NEW),
                 ("update", "lint", "--commit", "main"), ("update", "lint", "--path", "skills/lint"),
                 ("update", "nothing", "--commit", NEW)):
        assert hub.cli(*args)[0] == EXIT_USAGE, args

    assert hub.cli("opt-out", "lint")[0] == EXIT_OK
    code, text = hub.cli("update", "lint", "--commit", NEW, "--force")
    assert code == EXIT_FAILED and "nerva skills opt-in lint" in text
    assert hub.cli("opt-in", "lint")[0] == EXIT_OK
    assert hub.tree() == before and hub.requests == []

    (hub.target / "references" / "rules.md").write_bytes(b"my own rules\n")
    code, text = hub.cli("update", "lint", "--commit", NEW)
    assert code == EXIT_FAILED and "references/rules.md" in text and "--force" in text and hub.requests == []
    hub.halt.engage(reason="owner stop")
    assert hub.cli("update", "lint", "--commit", NEW, "--force")[0] == EXIT_FAILED
    assert hub.requests == [] and hub.manifest()["source_commit"] == OLD
    hub.halt.disengage()
    code, text = hub.cli("update", "lint", "--commit", NEW, "--force")
    assert code == EXIT_OK and hub.manifest()["source_commit"] == NEW, text


@pytest.mark.parametrize("fault,words", [
    ("no folder", "--path"), ("no skill file", "SKILL.md"), ("symlink", "references"),
    ("too many", "more than 64 reference"), ("renamed", "source_identity_mismatch")])
def test_an_update_to_a_commit_that_cannot_be_installed_says_why(hub, fault, words):
    before = hub.tree()
    if fault == "no folder":
        hub.files[NEW] = {"tools/lint/SKILL.md": _md("New steps.")}
    elif fault == "no skill file":
        hub.files[NEW] = {"skills/lint/README.md": b"gone\n"}
    elif fault == "symlink":
        hub.kinds["references"] = "symlink"
    elif fault == "too many":
        hub.files[NEW].update({f"skills/lint/references/n/{n}.md": b"x" for n in range(63)})
    else:
        hub.files[NEW] = {"skills/lint/SKILL.md": _md("New name.", name="linter")}
    code, text = hub.cli("update", "lint", "--commit", NEW)
    assert code == EXIT_FAILED and words in text, text
    assert hub.tree() == before
    if fault == "no folder":
        # The folder it moved to can hold another author's skill: named, and only with --force.
        code, text = hub.cli("update", "lint", "--commit", NEW, "--path", "tools/lint")
        assert code == EXIT_FAILED and "tools/lint" in text and "--force" in text
        code, text = hub.cli("update", "lint", "--commit", NEW, "--path", "tools/lint", "--force")
        assert code == EXIT_OK and hub.manifest()["source_path"] == "tools/lint/SKILL.md", text


@pytest.mark.parametrize("name", [".gitkeep", "my rules.md", "ghid\u0103.md"])
def test_a_reference_with_a_name_nobody_can_deliver_is_said_to_stop_the_command_too(hub, name):
    hub.files[NEW][f"skills/lint/references/{name}"] = b"x"
    hub.trust_tap(NEW)
    code, text = hub.cli("update", "lint")
    assert code == EXIT_FAILED and "unsafe_path" in text and "outside the skill's references/ folder" in text, text
    code, text = hub.cli("update", "lint", "--commit", NEW)
    assert code == EXIT_FAILED and "unsafe name" in text and hub.manifest()["source_commit"] == OLD, text


def test_an_update_the_hub_finishes_after_the_time_limit_is_not_called_failed_for_good(hub, monkeypatch):
    opened, waits = hub._open, []

    def slow(request, timeout=None):
        reply = opened(request, timeout)
        if request.get_method() == "POST":
            waits.append(timeout)
            raise TimeoutError("timed out")
        return reply

    monkeypatch.setattr(hub, "_open", slow)
    code, text = hub.cli("update", "lint", "--commit", NEW)
    assert code == EXIT_FAILED and "did not answer in time" in text and "nerva skills check" in text, text
    assert "no hub at" not in text and min(waits) >= 300
    assert hub.manifest()["source_commit"] == NEW          # what the sentence allows for


@pytest.mark.parametrize("path", ["./skills/lint", "/skills/lint", "skills/lint/SKILL.md", "skills\\lint", "/", "../lint"])
def test_a_folder_that_is_not_the_skills_own_is_refused_with_the_rule(hub, path):
    code, text = hub.cli("update", "lint", "--commit", NEW, "--path", path)
    assert code == nerva.EXIT_USAGE and "ending in lint" in text and "skills/lint" in text, text
    assert hub.requests == [] and hub.manifest()["source_commit"] == OLD


def test_a_skill_moved_past_its_tap_is_said_to_go_back_with_the_next_sweep(hub):
    newer = "c" * 40
    hub.files[newer] = {"skills/lint/SKILL.md": _md("Newest steps.")}
    code, text = hub.cli("update", "lint", "--commit", newer)
    assert code == EXIT_OK and "acme--skills is at @bbbbbbbb" in text and "nerva skills opt-out lint" in text


@pytest.mark.parametrize("layout,why", [("seven folders deep", "no tap can list"),
                                        ("more references than a tap takes", "its tap at @bbbbbbbb")])
def test_a_snapshot_leaves_out_what_its_taps_do_not_deliver_and_says_so(monkeypatch, tmp_path, layout, why):
    """One such skill used to make the whole exported file one that no hub imports."""
    from agents.cli import skill_sources

    hub = _imported(monkeypatch, tmp_path, layout)
    if "tap at" in why:
        hub.trust_tap(NEW)
    code, text = hub.cli("snapshot", "export", "-")
    assert code == EXIT_OK and skill_sources.parse_snapshot(text.encode())["skills"] == []
    assert why in json.loads(text)["not_exported"][0]["why"]


def test_a_catalog_skill_is_not_moved_to_a_named_commit(monkeypatch, tmp_path):
    hub = Hub(monkeypatch, tmp_path)
    assert hub.cli("install", "agentmail", "--from", "hermes-catalog")[0] == EXIT_OK
    code, text = hub.cli("update", "agentmail", "--commit", NEW)
    assert code == EXIT_FAILED and "catalog" in text and hub.requests == []


def test_a_legacy_skill_whose_built_text_was_not_recorded_needs_force(monkeypatch, tmp_path):
    """A SKILL.md the hub built from a manifest before it recorded that text cannot be compared."""
    hub = _imported(monkeypatch, tmp_path, "a legacy manifest")
    assert hub.manifest().get("skill_md_sha256") == hashlib.sha256((hub.target / "SKILL.md").read_bytes()).hexdigest()
    old = {k: v for k, v in hub.manifest().items() if k != "skill_md_sha256"}
    installed_as(hub.target, old)
    code, text = hub.cli("update", "lint", "--commit", NEW)
    assert code == EXIT_FAILED and "cannot tell" in text and "--force" in text
    assert hub.cli("update", "lint", "--commit", NEW, "--force")[0] == EXIT_OK


def test_a_skill_of_the_same_name_from_another_folder_of_the_repository_needs_force(hub):
    """One repository can hold two authors' ``lint``; a tap that moved folder names the other one."""
    hub.files[NEW] = {"packs/bob/lint/SKILL.md": _md("Bob's steps.")}
    hub.trust_tap(NEW, path="packs/bob")
    hub.requests.clear()
    before = hub.tree()
    code, text = hub.cli("update", "lint")
    assert code == EXIT_FAILED and "packs/bob/lint" in text and "skills/lint" in text and "--force" in text
    assert hub.tree() == before and hub.requests == []
    code, text = hub.cli("update", "lint", "--force")
    assert code == EXIT_OK and "packs/bob/lint" in text, text
    assert hub.manifest()["source_path"] == "packs/bob/lint/SKILL.md"


def test_under_a_named_profile_the_replaced_folder_is_not_kept_among_the_skills(monkeypatch, tmp_path):
    from agents.core.paths import user_skills_dir

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_PROFILE", "work")
    hub = Hub(monkeypatch, tmp_path, skills_dir=user_skills_dir())
    hub.trust_tap(OLD)
    assert hub.cli("install", "lint")[0] == EXIT_OK
    before = hub.tree()
    hub.trust_tap(NEW)
    code, text = hub.cli("update", "lint")
    assert code == EXIT_OK, text
    assert [p.name for p in hub.skills_dir.iterdir() if p.is_dir()] == ["lint"]
    (backup,) = hub.tmp.rglob("skill-update-backups/lint/*")
    assert tree(backup) == before and not backup.is_relative_to(hub.skills_dir)


@pytest.mark.parametrize("edit", ["changed", "deleted", "added"])
def test_an_edited_skill_refuses_the_update_until_force_and_then_the_edit_is_kept(hub, edit):
    path = hub.target / "references" / ("mine.md" if edit == "added" else "rules.md")
    if edit == "deleted":
        path.unlink()
    else:
        path.write_bytes(b"my own rules\n")
    before = hub.tree()
    code, text = hub.cli("update", "lint")
    assert code == EXIT_FAILED and f"references/{path.name}" in text and "--force" in text
    assert "nerva skills diff" not in text            # diff knows catalog and optional skills only
    assert hub.tree() == before and hub.requests == []
    code, text = hub.cli("update", "lint", "--force")
    assert code == EXIT_OK, text
    assert "references/mine.md" not in hub.tree() and hub.tree()["references/rules.md"] == b"new rules\n"
    (backup,) = (hub.tmp / "home").rglob("skill-update-backups/lint/*")
    assert tree(backup) == before


def test_an_edit_made_while_the_files_are_fetched_is_not_replaced(hub):
    hub.on_fetch = lambda: (hub.target / "SKILL.md").write_bytes(_md("Mine, just now."))
    code, text = hub.cli("update", "lint")
    assert code == EXIT_FAILED and "SKILL.md" in text
    assert (hub.target / "SKILL.md").read_bytes() == _md("Mine, just now.")
    assert hub.manifest()["source_commit"] == OLD


@pytest.mark.parametrize("fault", ["digest", "halt", "publish", "backup"])
def test_a_failed_update_leaves_the_installed_skill_as_it_was(hub, monkeypatch, fault):
    before = hub.tree()
    if fault == "digest":
        hub.files[NEW]["skills/lint/references/rules.md"] = b"swapped after the index was read\n"
    elif fault == "halt":
        hub.on_fetch = lambda: hub.halt.engage(reason="owner stop")
    elif fault == "publish":
        def broken(stage, target):
            raise OSError("no exclusive rename here")
        monkeypatch.setattr(importer_module, "_publish_stage_no_replace", broken)
    else:
        blocked = hub.tmp / "home" / "skill-update-backups"
        blocked.write_text("a file where the backups folder belongs")
    code, text = hub.cli("update", "lint")
    assert code == EXIT_FAILED, text
    assert hub.tree() == before
    assert sorted(p.name for p in hub.skills_dir.iterdir()) == ["lint"]
    assert hub.orch.skills.get_skill("lint").sandboxed is False
    assert not any(r["action"] == "skill.update" for r in hub.orch.intent_log.records)


def test_a_swap_cut_short_is_put_right_when_the_hub_starts_again(hub, monkeypatch):
    """Killed between its two renames, an update leaves no ``lint`` at all; the next start puts the old one back."""
    before, real = hub.tree(), pinned_update.os.rename

    def no_way_back(source, target):
        if target == hub.target:
            raise OSError("the hub is gone")
        real(source, target)

    def broken(stage, target):
        raise OSError("the hub is gone")

    with monkeypatch.context() as patch:
        patch.setattr(importer_module, "_publish_stage_no_replace", broken)
        patch.setattr(pinned_update.os, "rename", no_way_back)
        code, text = hub.cli("update", "lint")
    assert code == EXIT_FAILED and "skill-update-backups" in text and not hub.target.exists()

    hub.restart()

    assert hub.tree() == before
    assert sorted(p.name for p in hub.skills_dir.iterdir()) == ["lint"]
    assert hub.orch.skills.get_skill("lint").sandboxed is False
    # Cut short after the second rename, the new version is in place: it is what stays.
    left = hub.skills_dir / ".update-left"
    left.mkdir()
    shutil.copytree(hub.target, left / "lint")
    stage = hub.skills_dir / ".hermes-stage-left"     # the new files a killed update had ready
    shutil.copytree(hub.target, stage)
    assert len(hub.http.get("/skills/imported", headers=ADMIN).json()["imported"]) == 1
    shutil.rmtree(stage)
    (hub.skills_dir / ".update-mine").mkdir()
    (hub.skills_dir / ".update-mine" / "notes.md").write_text("not the hub's", encoding="utf-8")
    hub.restart()
    assert hub.tree() == before
    assert sorted(p.name for p in hub.skills_dir.iterdir()) == [".update-mine", "lint"]


@pytest.mark.parametrize("why,words", [
    ("dropped", "no longer lists it"), ("renamed", "name_mismatch"), ("digest", "digest_mismatch"),
    ("foreign", "not installed from this source")])
def test_a_failed_update_says_why_and_does_not_blame_an_edit(hub, why, words):
    if why == "dropped":
        hub.files[NEW] = {"skills/other/SKILL.md": _md("Other.", name="other")}
        hub.trust_tap(NEW)
    elif why == "renamed":
        hub.files[NEW] = {"skills/lint/SKILL.md": _md("New name.", name="linter")}
        hub.trust_tap(NEW)
    elif why == "digest":
        hub.files[NEW]["skills/lint/references/rules.md"] = b"swapped after the index was read\n"
    else:
        hub.on_fetch = lambda: (hub.target / "manifest.json").write_text("{}", encoding="utf-8")
    code, text = hub.cli("update", "lint")
    assert code == EXIT_FAILED and words in text, text
    assert "edited" not in text and "--force" not in text
    assert (hub.target / "SKILL.md").read_bytes() == COMMITS[OLD]["skills/lint/SKILL.md"]


def test_the_hub_updates_only_what_was_asked_of_it(hub):
    before = hub.tree()
    assert hub.http.post("/api/skills/taps/install", json={
        "tap": "acme--skills", "skill": "lint", "update": True, "expected_commit": OLD}).status_code in (401, 403)
    # Another commit is installed than the one the owner looked at.
    moved = hub.post_update(expected_commit="d" * 40)
    assert moved.status_code == 409 and moved.json()["reason"] == "changed_since_check"
    # A plain install still never replaces the folder.
    plain = hub.http.post("/api/skills/taps/install", json={"tap": "acme--skills", "skill": "lint"}, headers=ADMIN)
    assert plain.status_code >= 400
    for bad in ({"expected_commit": "main"}, {"expected_commit": None}, {"update": False}, {"force": "yes"}):
        assert hub.post_update(**bad).status_code == 422
    assert hub.tree() == before


@pytest.mark.parametrize("change,reason", [
    ({"source_repository": "other/skills"}, "not_from_source"),
    ({"source_catalog": "vendored"}, "not_from_source"),
    ({"imported": False}, "not_from_source"),
])
def test_a_folder_the_source_did_not_install_is_never_replaced(hub, change, reason):
    (hub.target / "manifest.json").write_text(json.dumps({**hub.manifest(), **change}), encoding="utf-8")
    before = hub.tree()
    answer = hub.post_update(force=True)
    assert answer.status_code == 409 and answer.json()["reason"] == reason
    assert hub.tree() == before and hub.requests == []


def test_updating_a_skill_that_is_not_installed_or_already_current_writes_nothing(hub):
    assert hub.cli("update", "lint")[0] == EXIT_OK
    hub.requests.clear()
    before = hub.tree()
    again = hub.post_update(expected_commit=NEW)
    assert again.status_code == 200 and again.json()["status"] == "current" and again.json()["changed"] is False
    assert hub.tree() == before and hub.requests == []
    code, text = hub.cli("update", "nothing")
    assert code == EXIT_USAGE and "not behind" in text
    hub.target.rename(hub.tmp / "elsewhere")
    assert hub.post_update().status_code == 404


# ── named opt-out / opt-in ──────────────────────────────────────────────────────

def test_opt_out_and_opt_in_are_commands():
    assert {"opt-out", "opt-in"} <= set(command_tree()["skills"])


def test_an_opted_out_skill_keeps_its_bytes_until_the_owner_opts_it_in(hub):
    before = hub.tree()
    code, text = hub.cli("opt-out", "lint")
    assert code == EXIT_OK and "lint" in text and "opted out" in text and "no update replaces it" not in text
    assert any(r["action"] == "skill.updates.opt_out" for r in hub.orch.intent_log.records)
    hub.restart()                                      # the choice is on disk, not in the process

    code, text = hub.cli("check")
    assert code == EXIT_OK and "opted out" in text
    code, text = hub.cli("update")
    assert code == EXIT_OK and "lint: skipped" in text  # nothing named: it is left alone, not a failure
    code, text = hub.cli("update", "lint", "--force")
    assert code == EXIT_FAILED and "nerva skills opt-in lint" in text
    # The hub refuses too, whoever asks: the choice is not a courtesy of the command.
    direct = hub.post_update(force=True)
    assert direct.status_code == 409 and direct.json()["reason"] == "opted_out"
    assert hub.tree() == before and hub.requests == []
    assert hub.cli("opt-out")[1].split() == ["lint"]

    code, text = hub.cli("opt-in", "lint")
    assert code == EXIT_OK, text
    assert "no skill is opted out" in hub.cli("opt-out")[1]
    assert hub.cli("update", "lint")[0] == EXIT_OK
    assert hub.manifest()["source_commit"] == NEW


def test_opt_out_names_an_installed_skill_with_a_source_and_needs_the_owner(hub):
    own = hub.skills_dir / "own"
    own.mkdir()
    (own / "SKILL.md").write_bytes(_md("Mine.", name="own"))
    for name, word in (("missing", "not installed"), ("own", "a marketplace install"), ("../lint", "slug")):
        code, text = hub.cli("opt-out", name)
        assert code != EXIT_OK and word in text, text
    assert hub.http.post("/api/skills/updates", json={"skill": "lint", "opted_out": True}).status_code in (401, 403)
    assert "no skill is opted out" in hub.cli("opt-in")[1]


def test_a_new_install_under_the_same_name_does_not_inherit_the_opt_out(hub):
    assert hub.cli("opt-out", "lint")[0] == EXIT_OK
    hub.target.rename(hub.tmp / "removed")
    assert hub.cli("install", "lint")[0] == EXIT_OK
    assert "no skill is opted out" in hub.cli("opt-out")[1]


def test_unreadable_choices_stop_updates_and_are_not_overwritten(hub):
    store = hub.tmp / "home" / "skills" / "source-updates.json"
    store.write_text("{not json", encoding="utf-8")
    before = hub.tree()
    code, text = hub.cli("update", "lint")
    assert code == EXIT_FAILED and "could not be read" in text
    assert hub.cli("opt-in", "lint")[0] != EXIT_OK
    assert store.read_text(encoding="utf-8") == "{not json" and hub.tree() == before


def test_an_opted_out_catalog_skill_stays_at_its_commit(monkeypatch, tmp_path):
    hub = Hub(monkeypatch, tmp_path)
    code, text = hub.cli("install", "agentmail", "--from", "hermes-catalog")
    assert code == EXIT_OK, text
    target = hub.skills_dir / "agentmail"
    sidecar = target / "manifest.json"
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    current = data["source_commit"]
    # As the hub would find it after an upgrade that carries a newer catalog.
    installed_as(target, {**data, "source_commit": OLD})
    assert hub.cli("opt-out", "agentmail")[0] == EXIT_OK
    before = tree(target)
    assert "nerva skills opt-in agentmail" in hub.cli("update", "agentmail")[1]
    for path, body in (("/api/skills/catalog/install", {"skill": "agentmail", "repair": True, "force": True}),
                       ("/api/skills/catalog/install", {"skill": "agentmail"}),
                       ("/skills/import", {"source": "hermes-catalog", "skill": "agentmail"})):
        answer = hub.http.post(path, json=body, headers=ADMIN)
        assert answer.status_code == 409 and answer.json()["reason"] == "opted_out", (path, answer.text)
    assert tree(target) == before
    # Restoring a deleted file at the same commit is a repair, not an update.
    installed_as(target, data)
    skill_md = (target / "SKILL.md").read_bytes()
    (target / "SKILL.md").unlink()
    assert hub.cli("catalog", "repair", "agentmail")[0] == EXIT_OK
    assert (target / "SKILL.md").read_bytes() == skill_md
    installed_as(target, {**data, "source_commit": OLD})
    assert hub.cli("opt-in", "agentmail")[0] == EXIT_OK
    monkeypatch.setattr(loader_module, "_writable_skills_dir", lambda: hub.skills_dir)
    code, text = hub.cli("update", "agentmail")
    assert code == EXIT_OK, text
    assert json.loads(sidecar.read_text(encoding="utf-8"))["source_commit"] == current
