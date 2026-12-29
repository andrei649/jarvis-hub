"""H343: the owner's side of a project's skills: the routes the Skills page uses and ``nerva skills
project``, both against the hub's real app. Only an admin decides, the decision crosses the
action kernel, and what is approved is exactly what was shown."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agents.core.skills import project_skills
from tests.test_h332_skill_package_scan import ADMIN, CAUTION, DANGER, _live_kernel, _md, hub  # noqa: F401
from tests.test_h349_skill_provenance_pin import _cli

BASE = "/api/skill-projects"


@pytest.fixture
def owner(hub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(project_skills, "data_path", lambda *parts: hub.tmp.joinpath("hubdata", *parts))
    monkeypatch.setattr(project_skills, "_SEEN", type(project_skills._SEEN)())
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(hub.tmp / "work"))
    hub.boot()
    hub.repo = hub.tmp / "work" / "shop"
    (hub.repo / ".git").mkdir(parents=True)
    hub.skill = hub.repo / ".agents" / "skills" / "deploy"
    hub.skill.mkdir(parents=True)
    (hub.skill / "SKILL.md").write_text(_md("deploy") + CAUTION, encoding="utf-8")
    hub.orch.get_setting = lambda key, default=None: str(hub.repo) if key == "llm.project_dir" else default
    hub.post = lambda verb, **body: hub.client.post(f"{BASE}/{verb}", json=body, headers=ADMIN)
    hub.get = lambda route="", **params: hub.client.get(BASE + route, params=params, headers=ADMIN)
    hub.used = lambda: set(project_skills.read_for(hub.loader, hub.repo).skills
                           if project_skills.read_for(hub.loader, hub.repo) else ())
    return hub


def test_every_route_is_an_admins(owner):
    root = str(owner.repo)
    assert owner.client.get(BASE).status_code in (401, 403)
    assert owner.client.get(BASE + "/project", params={"root": root}).status_code in (401, 403)
    assert owner.client.get(BASE + "/skill", params={"root": root, "path": "x"}).status_code in (401, 403)
    for verb in ("trust", "untrust", "approve"):
        assert owner.client.post(f"{BASE}/{verb}", json={"root": root}).status_code in (401, 403)
    assert project_skills.ProjectTrustStore().rows() == {}


def test_the_default_projects_skills_are_offered_trusted_reviewed_and_approved(owner):
    root = str(owner.repo)
    offered = owner.get().json()["projects"]
    assert [(p["root"], p["trust"], p["skills"]) for p in offered] == [(root, "untrusted", 1)]
    assert owner.used() == set()
    answer = owner.post("trust", root=root).json()
    assert answer["trust"] == "trusted" and answer["audited"] is True
    assert answer["skills"][0]["state"] == "doubtful" and owner.used() == set()

    path = answer["skills"][0]["path"]
    detail = owner.get("/skill", root=root, path=path).json()
    assert CAUTION.strip() in detail["files"][0]["text"] and detail["scan"]["verdict"] == "caution"
    (owner.skill / "SKILL.md").write_text(_md("deploy") + CAUTION + "More.\n", encoding="utf-8")
    stale = owner.post("approve", root=root, path=path, expected_fingerprint=detail["fingerprint"])
    assert (stale.status_code, stale.json()["reason"]) == (409, "reviewed_source_changed")
    detail = owner.get("/skill", root=root, path=path).json()
    done = owner.post("approve", root=root, path=path, expected_fingerprint=detail["fingerprint"])
    assert done.status_code == 200 and done.json()["approved"] is True and owner.used() == {"deploy"}

    assert owner.post("untrust", root=root).json()["changed"] is True
    assert owner.used() == set()
    assert owner.post("untrust", root=root).json()["changed"] is False
    assert [row["action"] for row in owner.log.rows] == [
        "skill.project_trust", "skill.project_approve", "skill.project_untrust"]


def test_a_dangerous_skill_is_shown_and_refused(owner):
    (owner.skill / "run.sh").write_text(DANGER, encoding="utf-8")
    root = str(owner.repo)
    assert owner.post("trust", root=root).status_code == 200
    detail = owner.get("/skill", root=root, path=".agents/skills/deploy").json()
    refused = owner.post("approve", root=root, path=".agents/skills/deploy", expected_fingerprint=detail["fingerprint"])
    assert (refused.status_code, refused.json()["reason"]) == (403, "scan_dangerous")
    assert "run.sh" in refused.json()["error"] and owner.used() == set()


def test_what_is_no_project_or_no_skill_is_refused_with_the_reason(owner):
    empty = owner.tmp / "work" / "empty"
    empty.mkdir()
    for root, reason in ((str(empty), "no_skills"), ("work/shop", "bad_path"), (str(empty / "gone"), "not_found")):
        assert owner.post("trust", root=root).json()["reason"] == reason
    path = ".agents/skills/deploy"
    mark = "sha256:" + "0" * 64
    assert owner.post("approve", root=str(owner.repo), path=path, expected_fingerprint=mark).status_code == 409
    owner.post("trust", root=str(owner.repo))
    for path in ("../../etc", ".agents/skills/other", ".agents/skills/deploy/../deploy"):
        assert owner.get("/skill", root=str(owner.repo), path=path).status_code == 404


def test_the_trust_crosses_the_kernel_as_a_permission_grant_and_a_halt_refuses_it(owner, monkeypatch, tmp_path):
    from agents.core.kernel import binding

    asked = []
    real = binding.make_action_kernel

    def recorded(orch):
        decide = real(orch)
        return lambda action: asked.append(action) or decide(action)

    monkeypatch.setattr(binding, "make_action_kernel", recorded)
    _live_kernel(owner, monkeypatch, tmp_path)
    root = str(owner.repo)
    owner.orch.kill_switch.engage(reason="test")
    refused = owner.post("trust", root=root)
    assert (refused.status_code, refused.json()["reason"]) == (403, "kernel_denied")
    assert project_skills.ProjectTrustStore().rows() == {}
    owner.orch.kill_switch.disengage()
    assert owner.post("trust", root=root).status_code == 200
    assert {a.kind for a in asked} == {"permission.grant"} and asked[-1].payload["key"] == f"project:{root}"


def test_a_failing_kernel_refuses_the_trust(owner, monkeypatch, tmp_path):
    from agents.core.kernel import binding

    _live_kernel(owner, monkeypatch, tmp_path)
    monkeypatch.setattr(binding, "make_action_kernel", lambda orch: (_ for _ in ()).throw(RuntimeError("down")))
    refused = owner.post("trust", root=str(owner.repo))
    assert (refused.status_code, refused.json()["reason"]) == (503, "kernel_error")


def test_the_terminal_does_the_same(owner, monkeypatch):
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "t")
    root = str(owner.repo)
    code, out, err, _ = _cli(["skills", "project", "list"], owner)
    assert code == 0 and f"{root}: 1 skill(s), not trusted" in out, err
    code, out, err, _ = _cli(["skills", "project", "trust", root], owner)
    assert code == 0 and "need your review" in out, err
    code, out, err, _ = _cli(["skills", "project", "show", root, "--skill", ".agents/skills/deploy"], owner)
    assert code == 0 and CAUTION.strip() in out and "package check: caution" in out, err
    mark = next(line.split(": ", 1)[1] for line in out.splitlines() if line.startswith("fingerprint: "))
    code, out, err, _ = _cli(["skills", "project", "approve", ".agents/skills/deploy", "--project", root,
                              "--fingerprint", mark], owner)
    assert code == 0 and owner.used() == {"deploy"}, err
    monkeypatch.chdir(owner.skill)                         # any folder of the project names it
    code, out, err, _ = _cli(["skills", "project", "show"], owner)
    assert code == 0 and "in use" in out, err
    code, out, err, _ = _cli(["skills", "project", "untrust", root], owner)
    assert code == 0 and owner.used() == set(), err


def test_the_routes_answer_plainly_while_the_hub_starts(owner, monkeypatch):
    from agents import web

    monkeypatch.setattr(web, "orch", SimpleNamespace(skills=None))
    assert owner.get().status_code == 503
