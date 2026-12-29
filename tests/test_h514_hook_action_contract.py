"""H514: a hook run is bound to the ``hook.exec`` action contract, kernel flag on or off.

docs/DAILY_USE_P0.md step 19 asks to "reject unauthorized hooks even with optional
features off". The Action Kernel is that optional feature (``JARVIS_ACTION_KERNEL``,
default off). With it on, a hook run crosses ``kernel.authorize`` as ``hook.exec`` and is
refused in plan mode, inside a read-only review, while approval mode is ``off``, when no
approval policy is reachable and when its receipt no longer names the store's active
hook. Each of those refusals is run here with the flag off and with it on: no process may
start in either case, and a guard fails closed. The contract itself
(``store.HOOK_EXEC_CONTRACT``) is pinned too: what it admits, the reason for each
refusal, and that the capability manifest names it.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.autonomy import irreversible
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.capability_manifests import ACTION_CAPABILITY_MANIFESTS
from agents.core.hooks import runner, store
from agents.core.kernel import plan_mode
from agents.core.llm.request_context import session_scope
from agents.core.security.capability import KillSwitch
from tests.support.trusted_python import NO_TRUSTED_PYTHON, trusted_dir, trusted_python

# The hook interpreter: one the validator itself accepts (see tests/support/trusted_python.py).
PY = trusted_python() or sys.executable

# A hook that leaves one line behind every time it really runs, and answers nothing.
SCRIPT = textwrap.dedent('''\
    import json, sys
    event = json.loads(sys.stdin.read())
    with open(sys.argv[1], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event": event["event"], "tool": event["tool_name"]}) + "\\n")
''')

# What the runner reports for the same refusal on each side of the flag.
PLAN_MODE = {"off": "plan_mode", "on": "kernel_denied"}
REVIEW = {"off": "read_only_review", "on": "kernel_denied"}
MODE_OFF = {"off": "approval_mode_off", "on": "kernel_queued"}
STALE = {"off": "receipt_mismatch", "on": "kernel_queued"}


class _Audit:
    def __init__(self):
        self.records = []

    def record(self, actor, action, why, metadata=None, **_kw):
        self.records.append({"actor": actor, "action": action, "why": why, "metadata": metadata})


class _Autonomy:
    """The approval queue as the hooks see it: ``govern_enqueue`` files a card and
    ``queue.get`` reads it back the way the durable store would (an accepted card is done)."""

    def __init__(self):
        self.policy = AutonomyPolicy()
        self.tasks = {}
        self.queue = self

    def get(self, task_id):
        task = self.tasks.get(task_id)
        if task is None:
            return None
        accepted = str(getattr(task, "decision", "") or "") in ("accept", "approve")
        return SimpleNamespace(**{**vars(task), "status": "done" if accepted else "blocked"})

    def govern_enqueue(self, agent, kind, title, payload=None, risk_tier=2, autonomy_level="ask",
                       origin="generated", attention_mode="interrupt"):
        task_id = len(self.tasks) + 1
        self.tasks[task_id] = SimpleNamespace(id=task_id, kind=kind, title=title, payload=dict(payload or {}),
                                              risk_tier=risk_tier, autonomy_level=autonomy_level)
        return task_id


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    for name in ("JARVIS_HOOKS", "NERVA_HOOKS", "JARVIS_SAFE_MODE", "NERVA_SAFE_MODE",
                 "JARVIS_ACTION_KERNEL", "NERVA_ACTION_KERNEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(runner, "admin_credential_configured", lambda: True)
    previous = plan_mode.set_default_store(plan_mode.PlanModeStore(tmp_path / "plan_mode.json"))
    runner._RUNS.clear()
    yield
    plan_mode.set_default_store(previous)


@pytest.fixture(params=["off", "on"])
def kernel(request, monkeypatch):
    """The Action Kernel flag: off is the default install."""
    if request.param == "on":
        monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    return request.param


@pytest.fixture()
def orch(monkeypatch, tmp_path):
    o = SimpleNamespace(autonomy=_Autonomy(), kill_switch=KillSwitch(tmp_path / "halt.json"),
                        intent_log=_Audit(), capabilities=None)
    monkeypatch.setattr("agents.core.app_state.get_orch", lambda: o)
    return o


@pytest.fixture()
def hook_files(tmp_path):
    if trusted_python() is None:
        pytest.skip(NO_TRUSTED_PYTHON)
    folder = trusted_dir(tmp_path / "hooks")
    script = folder / "hook.py"
    script.write_text(SCRIPT, encoding="utf-8")
    script.chmod(0o644)
    return SimpleNamespace(script=script, out=tmp_path / "out.jsonl")


def _started(files) -> list[dict]:
    """One entry per time the hook program really ran."""
    out = files.out
    return [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()] if out.exists() else []


def _active(orch, files, *, event="tool.before", guard=False) -> str:
    """Define a hook and accept its card as the owner. Returns the hook id."""
    asked = store.request_define(orch, event=event, argv=[PY, str(files.script), str(files.out)],
                                 guard=guard, timeout_s=5, name="h514")
    task = orch.autonomy.tasks[asked["pending"]]
    task.decision, task.decided_by = "accept", "owner"
    assert asyncio.run(irreversible.execute(task, orch=orch))["status"] == "ok"
    return asked["hook"]["id"]


def _before(orch, *, session=None, review=False) -> dict:
    """One ``tool.before`` pass, optionally inside a conversation or a read-only review."""

    async def scenario():
        with session_scope(session):
            if review:
                with plan_mode.read_only_floor("review"):
                    return await runner.before_tool("terminal_run", {"command": "ls"}, agent_id="jarvis",
                                                    session_id=session or "", orch=orch)
            return await runner.before_tool("terminal_run", {"command": "ls"}, agent_id="jarvis",
                                            session_id=session or "", orch=orch)

    return asyncio.run(scenario())


def _run(orch, row, event="tool.before", *, session=None) -> dict:
    """One run of *row* through ``runner.run_hook``, the funnel every hook run goes through."""
    fields = {"tool_name": "terminal_run", "tool_input": {"command": "ls"}, "agent_id": "jarvis",
              "session_id": session or "s1", "status": "ok"}

    async def scenario():
        with session_scope(session):
            return await runner.run_hook(row, event, fields, orch=orch)

    return asyncio.run(scenario())


# ── the same refusals with the kernel flag off and on ──────────────────────────

@pytest.mark.parametrize("guard", [False, True])
def test_plan_mode_stops_a_hook_before_any_process(kernel, orch, hook_files, guard):
    _active(orch, hook_files, guard=guard)
    plan_mode.default_store().enter("planning", owner=True, by="owner", task="plan the change")

    verdict = _before(orch, session="planning")

    assert _started(hook_files) == []                       # no process existed
    assert verdict["blocked"] is guard                      # a guard fails closed
    last = runner.recent_runs(1)[0]
    assert (last["outcome"], last["reason"]) == ("refused", PLAN_MODE[kernel])
    assert last["fail_open"] is (not guard)
    # The same hook still runs for a conversation that is not in plan mode.
    assert _before(orch, session="working")["blocked"] is False
    assert [seen["tool"] for seen in _started(hook_files)] == ["terminal_run"]


def test_plan_mode_stops_an_observer_hook_too(kernel, orch, hook_files):
    """Not only ``tool.before``: an observer run in a plan-mode conversation is refused
    the same way, and runs again outside it."""
    hook_id = _active(orch, hook_files, event="tool.after")
    plan_mode.default_store().enter("planning", owner=True, by="owner", task="plan the change")

    run = _run(orch, store.get(hook_id), event="tool.after", session="planning")

    assert _started(hook_files) == []
    assert (run["outcome"], run["reason"], run["blocked"]) == ("refused", PLAN_MODE[kernel], False)
    assert _run(orch, store.get(hook_id), event="tool.after", session="working")["outcome"] == "ok"
    assert [seen["event"] for seen in _started(hook_files)] == ["tool.after"]


def test_a_read_only_review_stops_a_hook_before_any_process(kernel, orch, hook_files):
    _active(orch, hook_files, guard=True)

    verdict = _before(orch, review=True)

    assert _started(hook_files) == []
    assert verdict["blocked"] is True and REVIEW[kernel] in verdict["message"]
    assert runner.recent_runs(1)[0]["reason"] == REVIEW[kernel]
    assert _before(orch)["blocked"] is False and len(_started(hook_files)) == 1


def test_approval_mode_off_stops_a_hook_and_ask_does_not(kernel, orch, hook_files):
    _active(orch, hook_files, guard=True)
    orch.autonomy.policy.mode = "off"

    verdict = _before(orch)

    assert _started(hook_files) == []
    assert verdict["blocked"] is True and MODE_OFF[kernel] in verdict["message"]
    assert runner.recent_runs(1)[0]["reason"] == MODE_OFF[kernel]
    # The card is the owner's standing approval of this exact hook, so it holds in "ask".
    orch.autonomy.policy.mode = "ask"
    assert _before(orch)["blocked"] is False and len(_started(hook_files)) == 1


@pytest.mark.parametrize("change", ["disable", "remove"])
def test_a_hook_switched_off_or_removed_after_it_was_listed_never_starts(kernel, orch, hook_files, change):
    """The runner works from the rows it listed; the store may have changed since. The
    receipt is checked against the store as it is now, so a stale row is not a hook."""
    hook_id = _active(orch, hook_files, guard=True)
    (listed,) = store.active_for("tool.before", "terminal_run")
    getattr(store, change)(orch, hook_id)

    run = _run(orch, listed)

    assert _started(hook_files) == []
    assert (run["outcome"], run["reason"], run["blocked"]) == ("refused", STALE[kernel], True)


def test_no_reachable_approval_policy_refuses_the_run(kernel, orch, hook_files):
    _active(orch, hook_files, guard=True)
    orch.autonomy.policy = None

    verdict = _before(orch)

    assert _started(hook_files) == []
    assert verdict["blocked"] is True and "governance_unavailable" in verdict["message"]


def test_an_unreadable_approval_mode_fails_closed(kernel, orch, hook_files):
    class _Broken(AutonomyPolicy):
        def effective_mode(self, agent=None):
            raise RuntimeError("settings unreadable")

    _active(orch, hook_files, guard=True)
    orch.autonomy.policy = _Broken()

    verdict = _before(orch)

    assert _started(hook_files) == []
    # The kernel leaves a mode it cannot read to the owner, so the run is not granted; without it the gate fails.
    reason = "kernel_queued" if kernel == "on" else "gate_unavailable"
    assert verdict["blocked"] is True and reason in verdict["message"]


def test_a_run_on_an_event_the_owner_did_not_approve_is_refused(kernel, orch, hook_files):
    """The card said tool.after ("it only observes"): the same program must not be run as a
    tool.before hook, where it would read the call's arguments and could block it."""
    hook_id = _active(orch, hook_files, event="tool.after")

    run = _run(orch, store.get(hook_id), event="tool.before")

    assert _started(hook_files) == []
    assert (run["outcome"], run["reason"]) == ("refused", "contract_denied:event_mismatch")
    assert _run(orch, store.get(hook_id), event="tool.after")["outcome"] == "ok"
    assert [seen["event"] for seen in _started(hook_files)] == ["tool.after"]


def test_a_row_nobody_approved_still_blocks_nothing(kernel, orch, hook_files):
    """The contract sits behind the approval check on purpose: a row that names no accepted
    card is not an owner hook, so its guard flag must not be able to block tool calls
    (the contract alone would refuse it as a failure, and a guard blocks on a failure)."""
    hook_id = _active(orch, hook_files, guard=True)
    path = store._store_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["hooks"][0]["approved_task_id"]
    path.write_text(json.dumps(data), encoding="utf-8")

    assert _before(orch)["blocked"] is False
    assert _started(hook_files) == []
    last = runner.recent_runs(1)[0]
    assert (last["hook"], last["outcome"], last["reason"]) == (hook_id, "skipped", "not_approved")


# ── the kernel flag off: the floors are read directly, the kernel is not called ──

def test_with_the_flag_off_the_kernel_is_not_called_and_an_approved_hook_runs(orch, hook_files, monkeypatch):
    def no_kernel(_orch):
        raise AssertionError("the Action Kernel was consulted with JARVIS_ACTION_KERNEL off")

    monkeypatch.setattr(runner, "kernel_for", no_kernel)
    _active(orch, hook_files, guard=True)

    assert _before(orch, session="working") == {"blocked": False, "message": None, "hook": None}
    assert len(_started(hook_files)) == 1
    assert not [r for r in orch.intent_log.records if r["action"] == "authorize:hook.exec"]


# ── the contract ───────────────────────────────────────────────────────────────

def test_the_contract_admits_the_approved_run_and_names_every_refusal(orch, hook_files, tmp_path):
    from agents.core.environments.terminal_contract import argv_fingerprint

    row = store.get(_active(orch, hook_files))
    view = store.hook_exec_view(row, event="tool.before", timeout=row["timeout_s"])

    verdict = store.HOOK_EXEC_CONTRACT.evaluate(view)
    assert verdict.admissible and verdict.requires_approval and verdict.kind == "hook.exec"
    assert view["hook_id"] == row["id"] and view["approved_task_id"] == row["approved_task_id"]
    assert view["binding_sha256"] == store.binding_digest(row)
    assert store.HOOK_EXEC_CONTRACT.evaluate({**view, "timeout": 1}).admissible      # a shorter run is fine

    wipe = ["/sbin/mkfs.ext4", "/dev/sda"]
    refusals = [
        ({"kind": "terminal.exec"}, "invalid_kind"),
        ({"hook_id": "hk-not-an-id"}, "invalid_hook"),
        ({"event": "tool.after"}, "event_mismatch"),
        ({"event": "no.such.event", "approved_event": "no.such.event"}, "event_mismatch"),
        ({"argv": [*view["argv"], "--more"]}, "argv_fingerprint_mismatch"),
        ({"argv": "not-a-list"}, "argv_fingerprint_mismatch"),
        ({"argv": wipe, "argv_sha256": argv_fingerprint(wipe)}, "hardline_denied"),
        ({"cwd": str(tmp_path)}, "cwd_outside_run_dir"),
        ({"timeout": row["timeout_s"] + 1}, "invalid_timeout"),
        ({"timeout": 0}, "invalid_timeout"),
        ({"timeout": True}, "invalid_timeout"),
        ({"max_timeout": store.TIMEOUT_CEILING_S + 1, "timeout": store.TIMEOUT_CEILING_S + 1}, "invalid_timeout"),
        ({"binding_sha256": "not-a-digest"}, "invalid_binding"),
        ({"approved_task_id": None}, "approval_missing"),
        ({"approved_task_id": True}, "approval_missing"),
        ({"approved_task_id": 0}, "approval_missing"),
    ]
    for change, reason in refusals:
        refused = store.HOOK_EXEC_CONTRACT.evaluate({**view, **change})
        assert (refused.admissible, refused.reason) == (False, reason), change


def test_the_capability_manifest_names_the_contract_the_runner_evaluates():
    manifest = ACTION_CAPABILITY_MANIFESTS["hook.exec"]
    module, _, name = str(manifest.contract_ref).partition(":")
    assert getattr(importlib.import_module(module), name) is store.HOOK_EXEC_CONTRACT
    assert store.HOOK_EXEC_CONTRACT.kind == manifest.action_kind == "hook.exec"
