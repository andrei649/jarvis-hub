"""H275 — safe mode: the hub boots with every owner customization left out, and nothing
it leaves out is a security gate.

When an install is broken by something the owner added (a persona that confuses the
model, a skill that crashes discovery, a job that runs away, an MCP server that hangs)
the owner needs to start it without that, fix it and start again. ``JARVIS_SAFE_MODE=1``
(or ``python serve.py --safe-mode``) leaves out skills that did not ship, the saved MCP
servers (without touching their saved configuration), acquired packages and extensions,
the owner's plugin grants, the ``*.local.md`` persona, contract and heartbeat overlays
(at construction and at the compaction boundary), and the owner's scheduled jobs. It
says so on every status surface and in the HUD. It only ever takes things away.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import safe_mode  # noqa: E402

REPO = repo_root


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for var in ("JARVIS_SAFE_MODE", "JARVIS_USER_HOME", "JARVIS_APP_ROOT", "JARVIS_PLUGIN_GRANTS"):
        # setenv first so the original state (often: unset) is what teardown restores,
        # even when a test writes the variable itself (serve's switch does).
        monkeypatch.setenv(var, "")
        monkeypatch.delenv(var)
    safe_mode.reset()
    yield
    safe_mode.reset()


def _on(monkeypatch):
    monkeypatch.setenv(safe_mode.ENV_NAME, "1")


# ── the flag and what it reports ─────────────────────────────────────────────────

@pytest.mark.parametrize("value,on", [("1", True), ("true", True), ("0", False), ("", False)])
def test_the_flag_is_read_at_call_time(monkeypatch, value, on):
    monkeypatch.setenv(safe_mode.ENV_NAME, value)
    assert safe_mode.enabled() is on


def test_status_names_the_layers_left_out_in_boot_order(monkeypatch, caplog):
    assert safe_mode.status() == {"enabled": False, "skipped": []}
    _on(monkeypatch)
    assert safe_mode.status() == {"enabled": True, "skipped": []}
    with caplog.at_level(logging.WARNING, logger="jarvis.safe_mode"):
        safe_mode.note("owner_jobs")
        safe_mode.note("owner_skills")
        safe_mode.note("owner_skills")
    assert safe_mode.status()["skipped"] == ["owner_skills", "owner_jobs"]
    assert [r.getMessage() for r in caplog.records] == ["Safe mode: owner jobs left out",
                                                        "Safe mode: owner skills left out"]
    with pytest.raises(ValueError):
        safe_mode.note("the_kernel")
    monkeypatch.delenv(safe_mode.ENV_NAME)
    assert safe_mode.status() == {"enabled": False, "skipped": []}


def test_the_serve_switch_sets_the_flag(monkeypatch):
    import serve

    assert serve.apply_safe_mode_switch(["--port", "8000"]) is False
    assert safe_mode.enabled() is False
    assert serve.apply_safe_mode_switch(["--safe-mode"]) is True
    assert safe_mode.enabled() is True


def test_the_flag_does_not_outlive_the_serve_switch_test():
    """Guards the fixture above: the switch writes the real environment."""
    assert safe_mode.enabled() is False


def test_the_runtime_processes_take_the_switch_too(monkeypatch):
    """Review-H275 F3: jarvis-runtime (the supervisor and the coordinator it spawns) runs
    the heartbeats, the owner jobs and the agents on the hub's data root, so the switch
    has to reach it as well."""
    from scripts import coordinator, runtime_supervisor

    class _Spawned(Exception):
        pass

    def spawn():
        raise _Spawned(runtime_supervisor._child_env().get(safe_mode.ENV_NAME))

    monkeypatch.setattr(runtime_supervisor, "_spawn", spawn)
    monkeypatch.setattr(sys, "argv", ["runtime_supervisor.py", "--safe-mode"])
    with pytest.raises(_Spawned) as spawned:
        runtime_supervisor.main()
    assert spawned.value.args == ("1",)                  # the coordinator inherits it
    monkeypatch.delenv(safe_mode.ENV_NAME)
    ran = []

    async def run():
        ran.append(safe_mode.enabled())

    monkeypatch.setattr(coordinator, "run", run)
    monkeypatch.setattr(logging, "basicConfig", lambda **_kwargs: None)
    monkeypatch.setattr(sys, "argv", ["coordinator.py"])
    coordinator.main()
    monkeypatch.setattr(sys, "argv", ["coordinator.py", "--safe-mode"])
    coordinator.main()
    assert ran == [False, True]


# ── skills: the shipped tree only ────────────────────────────────────────────────

def _user_skill(home: Path, name: str) -> None:
    d = home / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: An owner skill. Use when testing.\n---\n\nBody.\n",
                                encoding="utf-8")


def test_the_data_home_skills_are_left_out(monkeypatch, tmp_path):
    from agents.core.skills.loader import SkillLoader

    home = tmp_path / "Nerva"
    _user_skill(home, "owner-notes")
    monkeypatch.setenv("JARVIS_USER_HOME", str(home))
    normal = set(SkillLoader().discover())
    assert "owner-notes" in normal
    _on(monkeypatch)
    safe = set(SkillLoader().discover())
    assert "owner-notes" not in safe and safe == normal - {"owner-notes"}
    assert safe_mode.status()["skipped"] == ["owner_skills"]


def test_a_broken_data_home_skills_folder_is_not_even_read(monkeypatch, tmp_path):
    """The point of safe mode: an owner folder that breaks discovery is not opened."""
    from agents.core.skills.loader import SkillLoader

    home = tmp_path / "Nerva"
    _user_skill(home, "owner-notes")
    broken = home / "skills"
    real_iterdir = Path.iterdir

    def iterdir(self):
        if self == broken:
            raise OSError("unreadable owner folder")
        return real_iterdir(self)

    monkeypatch.setenv("JARVIS_USER_HOME", str(home))
    monkeypatch.setattr(Path, "iterdir", iterdir)
    with pytest.raises(OSError):
        SkillLoader().discover()
    _on(monkeypatch)
    assert "owner-notes" not in SkillLoader().discover()


def test_an_owner_skill_in_the_bundled_tree_is_left_out(monkeypatch, tmp_path):
    """In a checkout with no data home, generated and imported skills land in the
    bundled tree. Only a skill whose bytes match the release is loaded."""
    from agents.core.skills import loader as loader_mod

    shipped = sorted(p for p in (REPO / "skills").iterdir() if (p / "SKILL.md").exists())[0]
    tree = tmp_path / "skills"
    shutil.copytree(shipped, tree / shipped.name)
    _user_skill(tmp_path, "generated-thing")          # tmp_path/skills/generated-thing
    edited = tree / f"{shipped.name}-edited"
    shutil.copytree(shipped, edited)
    text = (edited / "SKILL.md").read_text(encoding="utf-8")
    text = re.sub(r"^(name: |# ).*$", lambda m: m.group(1) + edited.name, text, count=1, flags=re.MULTILINE)
    (edited / "SKILL.md").write_text(text + "\nOwner edit.\n", encoding="utf-8")
    monkeypatch.setattr(loader_mod, "SKILLS_DIR", tree)
    normal = loader_mod.SkillLoader().discover()
    assert {s.path.name for s in normal.values()} == {shipped.name, "generated-thing", edited.name}
    _on(monkeypatch)
    safe = loader_mod.SkillLoader().discover()
    assert {s.path.name for s in safe.values()} == {shipped.name}
    assert all(not s.external for s in safe.values())


def test_a_skill_approved_in_safe_mode_is_said_to_load_on_the_next_normal_boot(tmp_path, monkeypatch, caplog):
    """Review-H275 F6: approving signs the skill, but safe mode loads no skill that did
    not ship, so neither the log nor the answer may call it active."""
    from agents.core.routers import skills as skills_routes
    from agents.core.skills import loader as loader_mod

    (tmp_path / "tidy").mkdir()
    (tmp_path / "tidy" / "PENDING_REVIEW").touch()
    monkeypatch.setattr(loader_mod, "SKILLS_DIR", tmp_path)
    monkeypatch.setattr(loader_mod, "_user_skills_dir", lambda: None)
    monkeypatch.setattr(loader_mod, "_skill_generation_allowed", lambda _contract: True)
    monkeypatch.setattr(loader_mod.signing, "sign_skill", lambda _path, **_kwargs: "signed")
    loader = loader_mod.SkillLoader.__new__(loader_mod.SkillLoader)
    loader.skills = {}
    loader._approval_store = MagicMock()
    loader._load_skill = lambda _path: None
    monkeypatch.setattr(skills_routes, "get_orch", lambda: SimpleNamespace(skills=loader))
    _on(monkeypatch)
    with caplog.at_level(logging.INFO, logger=loader_mod.logger.name):
        body = asyncio.run(skills_routes.approve_generated_skill(
            "tidy", skills_routes.ReviewedSkillBody(
                expected_fingerprint=loader.pending_skill_fingerprint("tidy"))))
    assert body["approved"] is True and body["loaded"] is False and "normal boot" in body["message"]
    assert "activated" not in caplog.text and "normal boot" in caplog.text


def test_every_shipped_skill_still_loads_in_safe_mode(monkeypatch):
    from agents.core.skills.loader import SkillLoader

    normal = set(SkillLoader().discover())
    _on(monkeypatch)
    assert set(SkillLoader().discover()) == normal and normal


# ── MCP: none registered, the saved list untouched ───────────────────────────────

SAVED = [{"name": "fs", "command": "npx fs", "transport": "stdio"}]


def _web(monkeypatch):
    from agents import web
    from agents.core import settings_db

    orch = MagicMock()
    orch.mcp.servers = {}
    orch.mcp.to_config = MagicMock(return_value=[])
    monkeypatch.setattr(web, "orch", orch)
    writes = []
    monkeypatch.setattr(settings_db, "get_category", lambda cat: [{"key": "servers", "value": SAVED}] if cat == "mcp" else [])
    monkeypatch.setattr(settings_db, "put_category", lambda cat, data: writes.append((cat, data)) or (1, []))
    return web, orch, writes


def test_the_saved_mcp_servers_are_not_loaded_in_safe_mode(monkeypatch):
    web, orch, _ = _web(monkeypatch)
    web._load_mcp_config()
    orch.mcp.load_from_config.assert_called_once_with(SAVED)
    orch.mcp.load_from_config.reset_mock()
    _on(monkeypatch)
    web._load_mcp_config()
    orch.mcp.load_from_config.assert_not_called()
    assert safe_mode.status()["skipped"] == ["mcp_servers"]


def test_no_saved_mcp_server_is_not_reported_left_out(monkeypatch):
    """Review-H275 F4: a fresh settings DB seeds an empty list; nothing was left out."""
    from agents.core import settings_db

    web, orch, _ = _web(monkeypatch)
    monkeypatch.setattr(settings_db, "get_category", lambda cat: [{"key": "servers", "value": []}] if cat == "mcp" else [])
    _on(monkeypatch)
    web._load_mcp_config()
    orch.mcp.load_from_config.assert_not_called()
    assert safe_mode.status()["skipped"] == []


def test_the_saved_list_is_never_rewritten_from_an_empty_manager(monkeypatch):
    web, _orch, writes = _web(monkeypatch)
    _on(monkeypatch)
    web._save_mcp_config()
    assert writes == []
    monkeypatch.delenv(safe_mode.ENV_NAME)
    web._save_mcp_config()
    assert writes == [("mcp", {"servers": []})]


_TOKEN = "safe-mode-token"


@pytest.mark.parametrize("method,path,body", [
    ("post", "/api/admin/mcp", {"name": "new", "command": "x"}),
    ("delete", "/api/admin/mcp/fs", None),
])
def test_adding_or_removing_an_mcp_server_is_refused_in_safe_mode(monkeypatch, method, path, body):
    from fastapi.testclient import TestClient

    web, orch, writes = _web(monkeypatch)
    monkeypatch.setattr(web, "ADMIN_TOKEN", _TOKEN)
    orch.mcp.servers = {"fs": MagicMock(_proc=None)}
    _on(monkeypatch)
    client = TestClient(web.app)
    kwargs = {"headers": {"X-Admin-Token": _TOKEN}}
    if body is not None:
        kwargs["json"] = body
    resp = getattr(client, method)(path, **kwargs)
    assert resp.status_code == 409 and resp.json()["error"] == "safe_mode"
    assert set(orch.mcp.servers) == {"fs"} and writes == []


# ── acquired packages and extensions ─────────────────────────────────────────────

def test_the_acquisition_runtime_reports_itself_disabled(monkeypatch):
    from agents.core.acquisition.runtime import AcquisitionRuntime

    runtime = AcquisitionRuntime.__new__(AcquisitionRuntime)
    runtime._enabled = lambda: True
    runtime.extension_runtime = None
    runtime.package_store = object()
    runtime.sandbox_profile = object()
    assert runtime.is_enabled() is True
    _on(monkeypatch)
    assert runtime.is_enabled() is False
    assert runtime.extensions() is None                 # no extension can be activated
    assert safe_mode.status()["skipped"] == ["acquired_packages"]


def test_acquisition_that_was_never_on_is_not_reported_left_out(monkeypatch):
    """Review-H275 F4: acquisition is off by default; safe mode left nothing of it out."""
    from agents.core.acquisition.runtime import AcquisitionRuntime

    _on(monkeypatch)
    assert AcquisitionRuntime().is_enabled() is False
    assert safe_mode.status()["skipped"] == []


# ── plugin grants: only ever a widening, so none is kept ─────────────────────────

def test_the_owner_plugin_grants_are_dropped_and_nothing_else_moves(monkeypatch):
    from agents.core import plugin_gate

    monkeypatch.setenv("JARVIS_PLUGIN_GRANTS", "social_x:veronica,writeback_github:stark")
    monkeypatch.setenv("JARVIS_PLUGIN_LEAST_PRIVILEGE", "1")
    assert plugin_gate.grants_from_env() == {"social_x": {"veronica"}, "writeback_github": {"stark"}}
    normal = plugin_gate.PermissionGate()
    _on(monkeypatch)
    assert plugin_gate.grants_from_env() == {}
    safe = plugin_gate.PermissionGate()
    assert safe._grants == {} and safe.least_privilege is normal.least_privilege is True
    assert set(safe.plugins) == set(normal.plugins)
    # H490: the gate also switches every plugin off in safe mode.
    assert safe_mode.status()["skipped"] == ["plugin_grants", "plugins"]


def test_no_grant_configured_is_not_reported_as_left_out(monkeypatch):
    from agents.core import plugin_gate

    _on(monkeypatch)
    assert plugin_gate.grants_from_env() == {}
    assert safe_mode.status()["skipped"] == []


# ── persona, contract and heartbeat overlays ─────────────────────────────────────

def _app(tmp_path, monkeypatch, agent_id="foo"):
    root = tmp_path / "app"
    agent_dir = root / "agents" / agent_id
    agent_dir.mkdir(parents=True)
    (agent_dir / "SOUL.md").write_text("Shipped persona.\n", encoding="utf-8")
    identity = root / "agents" / "_identity"
    identity.mkdir(parents=True)
    (identity / "IDENTITY.md").write_text("Shipped contract.\n", encoding="utf-8")
    home = tmp_path / "Nerva"
    (home / "souls" / agent_id).mkdir(parents=True)
    monkeypatch.setenv("JARVIS_APP_ROOT", str(root))
    monkeypatch.setenv("JARVIS_USER_HOME", str(home))
    monkeypatch.delenv("JARVIS_SOUL_MAX_CHARS", raising=False)
    return root, home


@pytest.mark.parametrize("where", ["home", "repo"])
def test_the_persona_and_contract_overlays_give_way_to_the_shipped_files(tmp_path, monkeypatch, where):
    from agents.core.agent import identity_path, soul_path_for

    root, home = _app(tmp_path, monkeypatch)
    if where == "home":
        soul = home / "souls" / "foo" / "SOUL.local.md"
        contract = home / "souls" / "IDENTITY.local.md"
    else:
        soul = root / "agents" / "foo" / "SOUL.local.md"
        contract = root / "agents" / "_identity" / "IDENTITY.local.md"
    soul.write_text("Owner persona.\n", encoding="utf-8")
    contract.write_text("Owner contract.\n", encoding="utf-8")
    assert soul_path_for("foo") == soul and identity_path() == contract
    _on(monkeypatch)
    assert soul_path_for("foo") == root / "agents" / "foo" / "SOUL.md"
    assert identity_path() == root / "agents" / "_identity" / "IDENTITY.md"
    assert safe_mode.status()["skipped"] == ["persona_overlays"]


def test_without_an_overlay_nothing_is_reported_left_out(tmp_path, monkeypatch):
    from agents.core.agent import soul_path_for

    root, _home = _app(tmp_path, monkeypatch)
    _on(monkeypatch)
    assert soul_path_for("foo") == root / "agents" / "foo" / "SOUL.md"
    assert safe_mode.status()["skipped"] == []


def test_a_safe_mode_session_cannot_pick_an_overlay_up_at_the_boundary(tmp_path, monkeypatch):
    from agents.core.agent import Agent

    _root, home = _app(tmp_path, monkeypatch)
    _on(monkeypatch)
    agent = Agent.__new__(Agent)
    agent.id = "foo"
    agent.soul = {}
    agent._load_soul()
    assert agent.soul["content"] == "Shipped persona.\n"
    (home / "souls" / "foo" / "SOUL.local.md").write_text("Owner persona written mid-session.\n", encoding="utf-8")
    (home / "souls" / "IDENTITY.local.md").write_text("Owner contract written mid-session.\n", encoding="utf-8")
    agent.refresh_soul()
    assert agent.soul["content"] == "Shipped persona.\n"
    assert "Owner" not in str(agent.identity or {})


_HB = """---
agent: {agent}
cadence: cron:30 6 * * *
enabled: true
checklist:
  - {item}
---
# beat
"""


@pytest.mark.parametrize("where", ["home", "repo"])
def test_the_heartbeat_overlay_gives_way_to_the_shipped_schedule(tmp_path, monkeypatch, where):
    from agents.core.heartbeat import HeartbeatScheduler

    agents_dir = tmp_path / "agents"
    (agents_dir / "baz").mkdir(parents=True)
    (agents_dir / "baz" / "HEARTBEAT.md").write_text(_HB.format(agent="baz", item="shipped step"), encoding="utf-8")
    home = tmp_path / "Nerva"
    overlay = (home / "souls" / "baz" if where == "home" else agents_dir / "baz") / "HEARTBEAT.local.md"
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(_HB.format(agent="baz", item="owner step"), encoding="utf-8")
    monkeypatch.setenv("JARVIS_USER_HOME", str(home))

    normal = HeartbeatScheduler(agents_dir=str(agents_dir))
    normal.load_all()
    assert "owner step" in str(normal._heartbeat_configs["baz"])
    _on(monkeypatch)
    safe = HeartbeatScheduler(agents_dir=str(agents_dir))
    safe.load_all()
    assert "shipped step" in str(safe._heartbeat_configs["baz"])
    assert "owner step" not in str(safe._heartbeat_configs)
    assert safe_mode.status()["skipped"] == ["heartbeat_overlays"]
    overlay.unlink()
    safe_mode.reset()
    HeartbeatScheduler(agents_dir=str(agents_dir)).load_all()
    assert safe_mode.status()["skipped"] == []


def test_outside_safe_mode_the_data_homes_heartbeat_overlay_still_wins_over_the_repos(tmp_path, monkeypatch):
    """The review round rebuilt the overlay lookup; a normal boot keeps its precedence."""
    from agents.core.heartbeat import HeartbeatScheduler

    agents_dir = tmp_path / "agents"
    (agents_dir / "baz").mkdir(parents=True)
    (agents_dir / "baz" / "HEARTBEAT.md").write_text(_HB.format(agent="baz", item="shipped step"), encoding="utf-8")
    (agents_dir / "baz" / "HEARTBEAT.local.md").write_text(_HB.format(agent="baz", item="repo step"), encoding="utf-8")
    home = tmp_path / "Nerva"
    (home / "souls" / "baz").mkdir(parents=True)
    (home / "souls" / "baz" / "HEARTBEAT.local.md").write_text(_HB.format(agent="baz", item="home step"),
                                                               encoding="utf-8")
    monkeypatch.setenv("JARVIS_USER_HOME", str(home))
    beats = HeartbeatScheduler(agents_dir=str(agents_dir))
    beats.load_all()
    assert "home step" in str(beats._heartbeat_configs["baz"])


def test_an_unreadable_souls_folder_does_not_stop_a_safe_boot(tmp_path, monkeypatch):
    """Review-H275 F2: an overlay safe mode passes over is not probed in a way that can
    raise, so a souls folder that cannot be read (EACCES) is left out, not fatal."""
    from agents.core.agent import identity_path, soul_path_for
    from agents.core.heartbeat import HeartbeatScheduler

    root, home = _app(tmp_path, monkeypatch)
    (root / "agents" / "foo" / "HEARTBEAT.md").write_text(_HB.format(agent="foo", item="shipped step"),
                                                         encoding="utf-8")
    locked = home / "souls"
    real_exists = Path.exists

    def exists(self, *args, **kwargs):
        if locked in self.parents:
            raise PermissionError(13, "Permission denied", str(self))
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", exists)
    with pytest.raises(PermissionError):
        soul_path_for("foo")
    _on(monkeypatch)
    assert soul_path_for("foo") == root / "agents" / "foo" / "SOUL.md"
    assert identity_path() == root / "agents" / "_identity" / "IDENTITY.md"
    beats = HeartbeatScheduler(agents_dir=str(root / "agents"))
    beats.load_all()
    assert "shipped step" in str(beats._heartbeat_configs["foo"])
    assert safe_mode.status()["skipped"] == ["persona_overlays", "heartbeat_overlays"]


# ── the owner's scheduled jobs ───────────────────────────────────────────────────

def test_the_owner_jobs_stay_saved_and_are_not_scheduled(monkeypatch):
    from agents.core.scheduler_service import SchedulerService

    runner = MagicMock()
    runner.register_all.return_value = 3
    service = SchedulerService(SimpleNamespace(jobs=runner))
    service.schedule_owner_jobs()
    assert runner.register_all.call_count == 1
    _on(monkeypatch)
    service.schedule_owner_jobs()
    assert runner.register_all.call_count == 1
    assert safe_mode.status()["skipped"] == ["owner_jobs"]


class _Scheduler:
    """Enough APScheduler to see what the runner puts on it."""

    def __init__(self, running=True):
        self.running = running
        self.jobs: dict[str, dict] = {}

    def add_job(self, _fn, _trigger, *, id, **kwargs):
        self.jobs[id] = kwargs

    def remove_job(self, job_id):
        self.jobs.pop(job_id, None)

    def get_jobs(self):
        return [SimpleNamespace(id=key) for key in self.jobs]


@pytest.fixture()
def jobs(tmp_path):
    from agents.core.autonomy.jobs import JobRunner, JobStore

    sched = _Scheduler()
    store = JobStore(tmp_path / "jobs.db")
    yield JobRunner(store, orch=None, scheduler=lambda: sched, quiet=lambda: False), sched
    store.close()


_REMIND = {"name": "stretch", "schedule_text": "every 2 hours", "action": {"type": "remind", "message": "stretch"}}


def test_a_job_created_edited_or_resumed_in_safe_mode_stays_off_the_scheduler(jobs, monkeypatch):
    """Review-H275 F1: the boot is not the only way onto the scheduler. Creating, editing,
    resuming or running a job now saves it; none of them arms it until a normal boot."""
    runner, sched = jobs
    _on(monkeypatch)
    job, first_run, confirmation = runner.arm(**_REMIND, first_run=True)
    assert first_run is not None and "safe mode" in confirmation
    runner.edit(job.id, name="renamed")
    runner.pause(job.id, "by the owner")
    runner.resume(job.id)
    runner.request_run(job.id)
    assert sched.jobs == {}
    assert runner.store.get(job.id).name == "renamed"
    assert safe_mode.status()["skipped"] == ["owner_jobs"]
    monkeypatch.delenv(safe_mode.ENV_NAME)
    assert runner.register_all() == 1 and f"job-{job.id}" in sched.jobs


def test_the_confirmation_says_the_first_run_waits_while_the_scheduler_runs(jobs, monkeypatch):
    """In safe mode the scheduler is alive but holds no owner job: the first run is queued,
    not "now", and the confirmation says why."""
    runner, sched = jobs
    sched.running = True
    _on(monkeypatch)
    _job, first_run, confirmation = runner.arm(**_REMIND, first_run=True)
    assert first_run is not None
    assert confirmation.startswith("first run queued, then ") and "safe mode" in confirmation
    assert "first run now" not in confirmation


def test_a_manual_tick_fires_no_owner_job_in_safe_mode(jobs, monkeypatch):
    runner, sched = jobs
    sched.running = False
    runner.store.create(**_REMIND)
    _on(monkeypatch)
    with pytest.raises(ValueError, match="safe mode"):
        asyncio.run(runner.tick())


def test_run_now_is_refused_in_safe_mode(jobs, monkeypatch):
    from agents.core.routers import jobs as jobs_routes

    runner, sched = jobs
    job = runner.store.create(**_REMIND)
    monkeypatch.setattr(jobs_routes, "get_orch", lambda: SimpleNamespace(jobs=runner))
    _on(monkeypatch)
    resp = asyncio.run(jobs_routes.jobs_run(job.id))
    assert resp.status_code == 409 and _body(resp)["error"] == "safe_mode"
    assert runner.store.dispatch.outstanding() == [] and sched.jobs == {}


# ── said everywhere ──────────────────────────────────────────────────────────────

def _body(response):
    return json.loads(response.body)


def test_healthz_and_readyz_say_it_and_a_safe_hub_is_still_ready(monkeypatch):
    from agents.core.routers import ops

    assert _body(asyncio.run(ops.healthz()))["safe_mode"] is False
    monkeypatch.setattr(ops, "get_orch", lambda: SimpleNamespace(agents={"jarvis": object()}, channels={}))
    monkeypatch.setattr(ops, "_llm_snapshot", lambda orch: {})
    assert ops.readiness_snapshot()["safe_mode"] == {"enabled": False, "skipped": []}
    _on(monkeypatch)
    safe_mode.note("owner_jobs")
    assert _body(asyncio.run(ops.healthz()))["safe_mode"] is True
    snap = ops.readiness_snapshot()
    assert snap["ready"] is True and "reason" not in snap
    assert snap["safe_mode"] == {"enabled": True, "skipped": ["owner_jobs"]}


def test_the_status_routes_say_it(monkeypatch):
    """Both routes are called (review-H275 F5): /status is the one the HUD's banner reads."""
    from agents.core.routers import status as status_routes

    async def models():
        return {"providers": [], "backend": "none"}

    hub = SimpleNamespace(_enrich_agents=lambda: [], _sys_info=lambda: {}, _list_local_models=models)
    monkeypatch.setattr(status_routes, "get_orch", lambda: SimpleNamespace(channels={}))
    monkeypatch.setattr(status_routes, "_web", lambda: hub)
    monkeypatch.setattr(status_routes, "get_gateway", lambda: None)
    off = {"enabled": False, "skipped": []}
    assert asyncio.run(status_routes.api_status())["safe_mode"] == off
    assert _body(asyncio.run(status_routes.status()))["safe_mode"] == off
    _on(monkeypatch)
    safe_mode.note("mcp_servers")
    on = {"enabled": True, "skipped": ["mcp_servers"]}
    assert asyncio.run(status_routes.api_status())["safe_mode"] == on
    assert _body(asyncio.run(status_routes.status()))["safe_mode"] == on


# ── it only takes things away ────────────────────────────────────────────────────

def test_no_gate_reads_the_flag():
    """The kernel, the approval floor, the secrets, the security package and the
    egress policy never branch on safe mode, so it cannot relax any of them."""
    gates = [*(REPO / "agents/core/kernel").rglob("*.py"), *(REPO / "agents/core/security").rglob("*.py"),
             *(REPO / "agents/core/secrets").rglob("*.py")]
    gates += [p for p in (REPO / "agents/core").glob("*.py")
              if p.name.startswith(("egress", "turn_approvals", "approval", "tool_profiles", "capability_actions"))]
    assert gates
    offenders = [str(p.relative_to(REPO)) for p in gates
                 if "safe_mode" in p.read_text(encoding="utf-8") or "JARVIS_SAFE_MODE" in p.read_text(encoding="utf-8")]
    assert offenders == []


def test_every_reader_of_the_flag_only_leaves_something_out():
    """The one list of modules that read it; a new reader has to be added here, on purpose."""
    readers = sorted(p.relative_to(REPO).as_posix() for p in (REPO / "agents").rglob("*.py")
                     if "safe_mode" in p.read_text(encoding="utf-8") and p.name != "safe_mode.py")
    assert readers == sorted([
        # H227: the inspector's status line and `nerva inspect` only report the flag.
        "agents/cli/nerva.py",
        # H042: `nerva hub start --safe-mode` passes the switch on to serve.py.
        "agents/cli/hub_cmd.py",
        # H007: `nerva setup` starts a normal hub through that same command; it never reads the flag.
        "agents/cli/setup_cmd.py",
        # H610: only says why a plugin is off, and offers no switch and no review then.
        "agents/cli/plugins_cmd.py",
        "agents/core/plugin_permissions.py",
        "agents/core/inspector.py",
        "agents/core/acquisition/runtime.py",
        "agents/core/agent.py",
        # H592: no /personality overlay enters a turn, and the command refuses to change one.
        "agents/core/cognition/personality_presets.py",
        # H211: no UI plugin is opened, served or given a fact in safe mode, and the page says so.
        "agents/core/ui_plugins/frame.py",
        "agents/core/routers/ui_plugins.py",
        # H534: no port is opened for room satellites.
        "agents/core/voice/room_voice.py",
        # H343: a project's own skills are not read, trusted or not.
        "agents/core/skills/project_skills.py",
        # H642: nothing is imported or undone in safe mode, and the MCP routes' own refusal is asked.
        "agents/core/migration_plan.py",
        "agents/core/routers/migration.py",
        # H345: the reply to an approval says that the skill loads on the next normal start.
        "agents/core/skills/transfer.py",
        # H076: a channel's instructions and example messages stay out of the prompt.
        "agents/core/session_runtime.py",
        # H114: and its personality and skills, which the table of the channels says of each place.
        "agents/core/channels/profile.py",
        # H028: the installed packages stay closed, and the refusal says that safe mode is why.
        "agents/core/extensions/lifecycle.py",
        # H091: no request is made to a messenger that a package added.
        "agents/core/channels/packages.py",
        # H385: nothing is sent to the owner's Nous Portal account in safe mode.
        "agents/core/llm/nous_portal.py",
        "agents/core/commands.py",
        # H081: a reply that waits for another try keeps waiting; its text still expires.
        "agents/core/channels/redelivery.py",
        # H018, H070: the delivery check sends nothing in safe mode and says so.
        "agents/core/channels/live_trial.py",
        # H277: the advisory approval judge is off in safe mode (and reads cloud_fallback's
        # stricter value).
        "agents/core/autonomy/approval_judge.py",
        # H484: the approval dial reads the per-agent overrides through safe mode, which
        # serves only the ones that ask more (ask, off) and drops a looser one (auto).
        "agents/core/autonomy/mode.py",
        # H464c: a company sweep that finds safe mode on does nothing.
        "agents/core/autonomy/company_runtime.py",
        # Review-H275 F1: a job armed after the boot stays off the scheduler too.
        "agents/core/autonomy/jobs.py",
        # H319: an approved "run now" is refused, as the run button is.
        "agents/core/autonomy/jobs_proposals.py",
        # Text delivery also refuses recovery while safe mode is active.
        "agents/core/autonomy/jobs_text.py",
        "agents/core/routers/jobs.py",
        "agents/core/channels/outbound.py",
        # H083: resume is refused; H084 reload refuses activation in safe mode.
        "agents/core/channels/manager.py",
        "agents/core/maintenance_commands.py",
        # H084: saved-config reconciliation refuses activation and rechecks after awaits.
        "agents/core/mcp/client.py",
        # Only renders the manager's safe-mode refusal code.
        "agents/core/platform_commands.py",
        # H409: no lifecycle event is taken or sent to the owner's webhooks in safe mode.
        "agents/core/outbound_webhooks.py",
        # H017: name the refusal ChannelManager.activate gave; neither starts a channel in safe mode.
        "agents/core/channels/setup_check.py",
        # H118: the same words for the browser and voice channels.
        "agents/core/channels/local_check.py",
        "agents/core/routers/channel_config.py",
        # H507: an owner's off for the code-pattern warnings reads as on in safe mode.
        "agents/core/code_guidance.py",
        # H248: `--explain` names what a hub in safe mode uses instead of the value in effect.
        "agents/core/config_resolve.py",
        "agents/core/heartbeat.py",
        # Saved Chat work stays dormant. The owner can still inspect or clear it.
        "agents/core/session_background.py",
        "agents/core/room_discussion.py",       # H656: none is started, and one that ran is ended
        "agents/core/session_heartbeat.py",
        # H472: a conversation that asked about a card is neither told nor woken; it waits.
        "agents/core/kanban/chats.py",
        # G17: no owner hook runs in safe mode (a guard does not block either).
        "agents/core/hooks/runner.py",
        # The managed Hermes service only refuses enablement while safe mode is on.
        "agents/core/hermes_runtime/service.py",
        # H379: no background task goes to a cloud (it reads cloud_fallback's stricter value).
        "agents/core/llm/auxiliary_routes.py",
        # H490: the router's cloud fallback and the model pull cap read the stricter value.
        "agents/core/llm/hybrid_router.py",
        "agents/core/routers/model_setup.py",
        # H369: the daily read of the public model list is off.
        "agents/core/llm/model_catalog.py",
        # H378: the model-cost line a selection guard asks at reads the stricter value.
        "agents/core/llm/selection_guards.py",
        # H277: video analysis refuses execution entirely in safe mode.
        "agents/core/llm/video_policy.py",
        # H027: only the error codes "source_unsafe_mode" / "unsafe_backup_mode" (a file's
        # permission bits) contain the substring; the curator never reads the safe-mode flag.
        "agents/core/skills/curator_operations.py",
        "agents/core/memory_tool.py",
        # Block direct memory writes and vector changes. Report that curated memory stays out.
        "agents/core/learning/direct_memory.py",
        # H424: an approved row is not written in safe mode; it waits for the next normal boot.
        "agents/core/learning/held_writes.py",
        "agents/core/routers/memory_kg.py",
        "agents/core/routers/dashboard.py",  # safe mode refuses saving a chat fact
        # G12: the OpenAI-compatible API is a door the owner opened; safe mode keeps it shut.
        "agents/core/openai_api/policy.py",
        "agents/core/orchestrator.py",
        "agents/core/plugin_gate.py",
        "agents/core/project_context.py",
        # G11 (H545): an editor-supplied MCP server is refused in safe mode, like any added server.
        "agents/core/routers/acp.py",
        "agents/core/routers/mcp.py",
        "agents/core/routers/ops.py",
        "agents/core/routers/plugins.py",
        "agents/core/routers/security.py",
        # Review-H275 F6: an approval says the skill loads on the next normal boot.
        "agents/core/routers/skills.py",
        "agents/core/routers/status.py",
        "agents/core/routers/webhooks.py",
        "agents/core/scheduler_service.py",
        # H248: a posture forces nothing in safe mode, for the store's readers either.
        "agents/core/settings_db.py",
        "agents/core/skills/loader.py",
        # H156: an edit is refused in safe mode, where overlays are not read.
        "agents/core/soul_edit.py",
        # H202: the owner's roster (created, renamed, retired agents) is an overlay too: not
        # laid over the shipped registry in safe mode, and every change refused there.
        "agents/core/agent_roster.py",
        # H311: no picture goes to an image model outside this computer.
        "agents/core/vision_tool.py",
        # H613: the Piper binary and the voice command providers do not run in safe mode.
        "agents/core/voice/command_settings.py",
        "agents/core/voice/local_providers.py",
        # H030: the setup notes only say that safe mode is why a plugin or a server is off.
        "agents/core/tool_setup.py",
        # Review round 2 (MINOR 2): the worker's refusal vocabulary names the voice
        # handler's "safe_mode" refusal reason; it never reads the flag.
        "agents/core/autonomy/worker.py",
        "agents/web.py",
    ])


def test_safe_mode_leaves_the_managed_hermes_runtime_disabled(monkeypatch):
    from agents.core.hermes_runtime.service import HermesRuntimeService

    monkeypatch.setenv("JARVIS_HERMES_ENABLED", "1")
    assert HermesRuntimeService.enabled() is True
    _on(monkeypatch)
    assert HermesRuntimeService.enabled() is False
