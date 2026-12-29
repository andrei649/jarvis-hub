"""H219: the owner chooses the execution target of terminal commands once, and every tool runs there.

One booted hub serves the file, with a scripted model on loopback, the real approval path and a ``docker``
program that runs what it is given (``fake_docker``). ``where.py`` prints whether it ran in a container.
"""
from __future__ import annotations

import json
import os
import sys

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, managed_scope, settings_db
from agents.core.environments import target_config
from agents.core.memory import session_index
from tests.fake_docker import FakeDocker
from tests.platform_marks import fake_docker_posix
from tests.test_d05_session_checkouts import Hub as ChatHub
from tests.test_h066_chat_edit_permission import Model

pytestmark = fake_docker_posix

OWNER, USER = {"X-Admin-Token": "d05-owner"}, {"X-User-Token": "h219-user"}
WHERE = "import os\nprint('container' if 'IN_FAKE_CONTAINER' in os.environ else 'this computer')\n"
IN_A_CONTAINER = 'if test -n "$IN_FAKE_CONTAINER"; then echo in a container; else echo on this computer; fi'
SANDBOX, HERE = "isolated-sandbox", "local-host"


class Hub(ChatHub):
    docker: FakeDocker

    def ask(self, session, *calls) -> list[int]:
        """Without the alerts of the system monitor, which come whenever a service of this computer is down."""
        return [card for card in super().ask(session, *calls) if self.task(card).kind != "monitor.alert"]

    def targets(self) -> dict:
        answer = self.client.get("/api/environments/targets", headers=OWNER)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def row(self, name: str) -> dict:
        return next(row for row in self.targets()["targets"] if row["name"] == name)

    def choose(self, name: str, headers=OWNER):
        return self.client.put("/api/environments/chosen", headers=headers, json={"target": name})

    def switch(self, name: str, enabled: bool):
        return self.client.put(f"/api/environments/targets/{name}", headers=OWNER, json={"enabled": enabled})

    def task(self, card: int):
        return self.orch.autonomy_queue.get(card)

    def ran(self, card: int) -> dict:
        self.accept(card)
        return self.task(card).result["result"]

    def told(self) -> dict:
        """What the model read of its last tool call."""
        said = [m["content"] for request in self.model.requests for m in request["messages"] if m["role"] == "tool"][-1]
        return json.loads(said[said.index("{"):said.rindex("}") + 1])

    def say(self, text: str) -> list[int]:
        """Write *text* in the chat; the cards it left."""
        self.orch.loop_detector.reset()
        before = {t.id for t in self.orch.autonomy_queue.list(limit=1000)}
        answer = self.client.post("/chat", headers=OWNER, json={"message": text, "session_id": "h219"})
        assert answer.status_code == 200, answer.text
        self.reply = answer.json()["reply"]
        return sorted(t.id for t in self.orch.autonomy_queue.list(limit=1000)
                      if t.id not in before and t.kind != "monitor.alert")


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents import web

    before, home = dict(os.environ), tmp_path_factory.mktemp("h219")
    root = (home / "files").resolve()
    root.mkdir()
    (root / "where.py").write_text(WHERE, encoding="utf-8")
    (root / "Makefile").write_text(f"test:\n\t{sys.executable} where.py\n", encoding="utf-8")
    docker, model = FakeDocker(home), Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "PATH": docker.path, "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(root),
            "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"], "JARVIS_USER_TOKEN": USER["X-User-Token"],
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "JARVIS_ACTION_KERNEL": "1", "JARVIS_TERMINAL_TARGETS": "1", "JARVIS_TERMINAL_LOCAL_HOST": "1",
            "JARVIS_TERMINAL_LOCAL_ROOTS": str(root), "JARVIS_KEY_DIR": str(home / "keys"),
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True, "project_dir": str(root)})
        settings_db.put_category("memory", {"session_titles": False})
        settings_db.put_category("commands", {"quick_commands": {"where": {
            "type": "exec", "command": f"sh -c '{IN_A_CONTAINER}'"}}})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            hub = Hub(client, web.orch, root, model)
            hub.docker = docker
            hub.new_chat("h219")
            yield hub
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture(autouse=True)
def as_shipped(hub):
    yield
    settings_db.put_category("terminal", {"default_target": "", "targets": {}})


def _commands(hub) -> list[str]:
    return [words[-1] for words in hub.docker.calls("run")]


# ── the saved target is where tools run ──────────────────────────────────────

def test_the_model_the_quick_commands_and_the_try_run_on_the_saved_target(hub):
    assert hub.targets()["chosen"] == HERE and hub.targets()["saved"] is False
    chosen = hub.choose(SANDBOX)
    assert chosen.status_code == 200 and chosen.json()["chosen"] == SANDBOX and chosen.json()["saved"] is True
    settings_db._initialized = False                                    # as after a restart: read from the file again
    settings_db._last_good_values.clear()

    (asked,) = hub.ask("h219", ("terminal_run", {"command": IN_A_CONTAINER}))
    (quick,) = hub.say("/where")
    tried = hub.client.post("/api/environments/try", headers=OWNER, json={})
    assert tried.status_code == 202
    cards = asked, quick, tried.json()["task_id"]
    assert [hub.task(card).payload["args"]["target"] for card in cards] == [SANDBOX] * 3
    outcomes = [hub.ran(card) for card in cards]
    assert [(out["ok"], out["target"], out["backend"]) for out in outcomes] == [(True, SANDBOX, "docker")] * 3
    assert outcomes[0]["stdout"] == outcomes[1]["stdout"] == "in a container\n"
    assert _commands(hub)[-1] == "hostname" and hub.row(SANDBOX)["last_used"]

    assert hub.choose(HERE).status_code == 200
    ran = len(_commands(hub))
    (asked,) = hub.ask("h219", ("terminal_run", {"command": f"{sys.executable} where.py"}))
    (quick,) = hub.say("/where")
    outcomes = [hub.ran(card) for card in (asked, quick)]
    assert [(out["target"], out["backend"], out["stdout"].strip()) for out in outcomes] == [
        (HERE, "local", "this computer"), (HERE, "local", "on this computer")]
    assert len(_commands(hub)) == ran


def test_a_card_that_waits_keeps_the_target_it_shows(hub):
    (card,) = hub.ask("h219", ("terminal_run", {"command": f"{sys.executable} where.py"}))
    assert hub.choose(SANDBOX).status_code == 200
    assert hub.task(card).payload["args"]["target"] == HERE
    out = hub.ran(card)
    assert (out["target"], out["stdout"].strip()) == (HERE, "this computer")


def test_the_check_of_a_project_runs_on_the_saved_target_and_never_quietly_elsewhere(hub):
    (card,) = hub.say("/verify run test")
    assert hub.task(card).payload["args"]["target"] == HERE
    hub.choose(SANDBOX)
    assert hub.say("/verify run test") == []
    assert f"commands go to {SANDBOX}, which does not have this project's folder" in hub.reply
    assert "Build → Execution targets" in hub.reply


def test_the_model_is_told_where_a_command_goes_when_it_names_no_target(hub):
    hub.choose(SANDBOX)
    hub.ask("h219", ("time", {}))
    tool = next(t["function"] for t in hub.model.requests[-1]["tools"] if t["function"]["name"] == "terminal_run")
    assert tool["parameters"]["required"] == ["command"]
    assert f"Leave it out for {SANDBOX}, the owner's choice." in tool["parameters"]["properties"]["target"]["description"]


# ── a target that is off ─────────────────────────────────────────────────────

def test_a_target_switched_off_is_refused_before_anybody_is_asked_and_for_a_card_that_waits(hub):
    (waits,) = hub.ask("h219", ("terminal_run", {"command": f"{sys.executable} where.py"}))
    assert hub.switch(HERE, False).status_code == 200
    row = hub.row(HERE)
    assert (row["usable"], row["enabled"], row["why"]["code"]) == (False, False, "switched_off")
    for args in ({"command": "hostname"}, {"command": "hostname", "target": HERE}):
        assert hub.ask("h219", ("terminal_run", args)) == []
        assert hub.told()["reason"] == "target_disabled" and "Nothing ran." in hub.told()["detail"]
    assert hub.say("/where") == [] and "local-host is off" in hub.reply
    hub.client.post(f"/autonomy/tasks/{waits}/decision", headers=OWNER, json={"action": "accept"})
    hub.client.portal.call(lambda: hub.orch.autonomy.tick(limit=5, task_id=waits))
    assert "target_disabled" in json.dumps(hub.task(waits).result)
    assert HERE not in hub.orch._autonomy._target_registry().usable_names("jarvis", "terminal.exec")
    assert hub.choose(HERE).json()["reason"] == "target_unusable"
    assert hub.switch(HERE, True).json()["ok"] is True and hub.row(HERE)["usable"] is True


@pytest.mark.parametrize("off, target, flag", [
    ("JARVIS_TERMINAL_LOCAL_HOST", HERE, "NERVA_TERMINAL_LOCAL_HOST"),
    ("JARVIS_TERMINAL_TARGETS", SANDBOX, "NERVA_TERMINAL_TARGETS"),
    ("JARVIS_ACTION_KERNEL", SANDBOX, "NERVA_ACTION_KERNEL"),
])
def test_a_choice_never_switches_on_what_the_hubs_own_switches_hold_off(hub, monkeypatch, off, target, flag):
    monkeypatch.setenv(off, "0")
    refused = hub.choose(target)
    assert refused.status_code == 409 and flag in refused.json()["detail"]
    assert hub.row(target)["usable"] is False and flag in hub.row(target)["why"]["needs"]
    hub.switch(target, True)
    assert hub.row(target)["usable"] is False


def test_a_container_is_never_replaced_by_this_computer(hub, monkeypatch):
    hub.choose(SANDBOX)
    monkeypatch.setattr(hub.orch.sandbox, "_has_docker", False)
    assert "Docker does not answer" in hub.row(SANDBOX)["why"]["said"]
    assert hub.ask("h219", ("terminal_run", {"command": "hostname"})) == []
    assert hub.told()["reason"] == "docker_backend_unavailable"
    assert hub.say("/where") == [] and "Docker does not answer" in hub.reply


def test_a_saved_choice_that_is_not_valid_leaves_no_target(hub):
    with settings_db.get_conn() as conn:
        conn.execute("UPDATE settings SET value=? WHERE category='terminal' AND key='targets'", (json.dumps({HERE: "yes"}),))
    assert hub.ask("h219", ("terminal_run", {"command": "hostname", "target": HERE})) == []
    assert hub.told()["reason"] == "target_config_unreadable"
    assert hub.orch._autonomy._target_registry().names() == []
    assert hub.client.get("/api/environments/targets", headers=OWNER).status_code == 503


# ── who may choose, and what is kept of it ───────────────────────────────────

def test_only_the_owner_chooses_and_each_change_is_in_the_audit_log_before_it_is_made(hub, monkeypatch):
    assert hub.choose(SANDBOX, headers=USER).status_code in (401, 403)
    assert hub.client.get("/api/environments/targets", headers=USER).status_code in (401, 403)
    assert hub.choose(SANDBOX).status_code == 200 and hub.switch(HERE, False).status_code == 200
    events = [event.content_preview for event in hub.orch.audit.query(limit=20)]
    assert any(f"execution target: {HERE} -> {SANDBOX}" in line for line in events)
    assert any(f"execution target {HERE}: enabled=false" in line for line in events)

    def full(_event):
        raise OSError("disk full")

    monkeypatch.setattr(hub.orch.audit, "log", full)
    assert hub.switch(HERE, True).status_code == 503 and hub.row(HERE)["enabled"] is False


def test_the_kernel_refuses_a_change_while_the_kill_switch_is_on(hub):
    hub.orch.kill_switch.engage("global", "test")
    try:
        refused = hub.choose(SANDBOX)
    finally:
        hub.orch.kill_switch.disengage("global")
    assert refused.status_code == 403 and refused.json()["reason"] == "kernel_denied"
    assert hub.targets()["chosen"] == HERE


@pytest.mark.parametrize("name, status, reason", [
    ("nowhere", 404, "target_missing"), ("bonobo-windows", 409, "target_reserved"), ("pi-house", 409, "target_unusable"),
    ("../etc", 422, None), ("", 422, None)])
def test_a_target_that_cannot_run_a_command_cannot_be_chosen(hub, name, status, reason):
    answer = hub.choose(name)
    assert answer.status_code == status and answer.json().get("reason") == reason


def test_the_settings_page_an_import_and_the_command_line_leave_the_choice_to_its_own_page(hub):
    for values in ({"default_target": SANDBOX}, {"targets": {HERE: {"enabled": False}}}):
        answer = hub.client.put("/api/admin/settings/terminal", headers=OWNER, json={"values": values})
        assert answer.status_code == 422 and "Execution targets" in answer.text
    assert hub.targets()["chosen"] == HERE and hub.row(HERE)["enabled"] is True
    assert target_config.problem("targets", {HERE: {"enabled": "no"}}) and target_config.problem("default_target", "a b")


def test_two_changes_of_different_targets_at_once_are_both_kept(hub):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda name: hub.switch(name, False).status_code, (HERE, SANDBOX)))
    assert answers == [200, 200] and [hub.row(name)["enabled"] for name in (HERE, SANDBOX)] == [False, False]


def test_a_choice_an_administrator_pinned_is_not_changed_here(hub, monkeypatch):
    def pinned(category, values):
        raise managed_scope.ManagedRefused("an administrator set it", names=["terminal.default_target"])

    monkeypatch.setattr(managed_scope, "split_setting_write", pinned)
    assert hub.choose(SANDBOX).status_code == 409
