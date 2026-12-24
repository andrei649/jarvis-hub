"""H514: an owner hook on a running hub, with the Action Kernel off and on.

One booted hub. The hook is added and approved through the hub's own routes, the tool call
is one a model makes through the hub's own tool loop, and what happened is read back from
the hub's own audit route. ``test_h514_hook_action_contract.py`` holds the runner itself to
the same rules.
"""

from __future__ import annotations

import json
import os
import textwrap
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core.hooks import store
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from tests.support.trusted_python import NO_TRUSTED_PYTHON, trusted_dir, trusted_python

ADMIN = {"X-Admin-Token": "h514-admin"}

# Leaves one line behind every time it really runs, and blocks the text "stop me".
SCRIPT = textwrap.dedent('''\
    import json, sys
    event = json.loads(sys.stdin.read())
    with open(sys.argv[1], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event": event["event"], "tool": event["tool_name"]}) + "\\n")
    if (event["tool_input"] or {}).get("value") == "stop me":
        print(json.dumps({"action": "block", "message": "the owner said no"}))
''')


class _Model:
    """A model that calls ``echo`` once and then answers."""

    supports_tools = True

    def __init__(self, value: str):
        self.value, self.seen = value, []

    async def generate_tool_turn(self, **kwargs):
        self.seen.append([dict(message) for message in kwargs["messages"]])
        if len(self.seen) > 1:
            return ToolTurn(content="done", finish_reason="stop")
        arguments = {"value": self.value}
        return ToolTurn(tool_calls=(ToolCall("call-1", "echo", json.dumps(arguments), arguments),),
                        finish_reason="tool_calls")


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    if trusted_python() is None:
        pytest.skip(NO_TRUSTED_PYTHON)
    import agents.web as web
    from agents.core.security.anchor import INTENT_PATH

    # The hub starts an audit log of its own: in a folder that tests share, an earlier one may
    # have signed its entries with another key, and this file asks whether the whole log verifies.
    aside = INTENT_PATH.with_name("intent_log.before-h514.json")
    if INTENT_PATH.exists():
        INTENT_PATH.replace(aside)
    before = dict(os.environ)
    patch = pytest.MonkeyPatch()
    patch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    for name in ("JARVIS_HOOKS", "NERVA_HOOKS", "JARVIS_SAFE_MODE", "NERVA_SAFE_MODE",
                 "JARVIS_ACTION_KERNEL", "NERVA_ACTION_KERNEL"):
        patch.delenv(name, raising=False)
    try:
        with TestClient(web.app, headers=ADMIN) as client:
            client.orch = web.orch
            reply = client.put("/api/admin/settings/llm", json={"values": {"tool_loop_enabled": True}})
            assert reply.status_code == 200, reply.text
            yield client
            client.put("/api/admin/settings/llm", json={"values": {"tool_loop_enabled": False}})
    finally:
        patch.undo()
        os.environ.clear()
        os.environ.update(before)
        if aside.exists():
            aside.replace(INTENT_PATH)


@pytest.fixture(params=["off", "on"])
def kernel(request, monkeypatch):
    """The Action Kernel flag: off is the default install."""
    if request.param == "on":
        monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    else:
        monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
    return request.param


@pytest.fixture()
def hook(hub, tmp_path):
    folder = trusted_dir(tmp_path / "hooks")
    script = folder / "hook.py"
    script.write_text(SCRIPT, encoding="utf-8")
    script.chmod(0o644)
    made = SimpleNamespace(out=tmp_path / "out.jsonl", id=None, task=None)

    def ask(event="tool.before", guard=True):
        reply = hub.post("/api/hooks", json={"event": event, "guard": guard, "timeout_s": 20, "name": "h514",
                                             "argv": [trusted_python(), str(script), str(made.out)]})
        assert reply.status_code == 202, reply.text
        made.id, made.task = reply.json()["hook"]["id"], reply.json()["task_id"]
        return made

    made.ask = ask
    yield made
    if made.id is not None:
        hub.delete(f"/api/hooks/{made.id}")


def _decide(hub, hook, action):
    reply = hub.post(f"/autonomy/tasks/{hook.task}/decision", json={"action": action})
    assert reply.status_code == 200, reply.text


def _accept(hub, hook):
    _decide(hub, hook, "accept")
    deadline = time.monotonic() + 15
    while _row(hub, hook)["status"] != "active":
        assert time.monotonic() < deadline, _row(hub, hook)
        hub.portal.call(hub.orch.autonomy.tick)


def _row(hub, hook):
    return next(row for row in hub.get("/api/hooks").json()["hooks"] if row["id"] == hook.id)


def _model_calls_echo(hub, value="hello") -> dict:
    """One model turn through the hub's tool loop. Returns what the model read back."""
    model = _Model(value)

    async def turn():
        return await hub.orch.agent_tool_runtime.run(agent_id="jarvis", backend=model, model="local",
                                                     prompt="use echo")

    assert hub.portal.call(turn) == "done"
    return json.loads(next(m for m in model.seen[1] if m["role"] == "tool")["content"])


def _started(hook) -> list[dict]:
    if not hook.out.exists():
        return []
    return [json.loads(line) for line in hook.out.read_text(encoding="utf-8").splitlines()]


def _audit(hub, hook=None, action="hook.run") -> list[dict]:
    reply = hub.get("/api/security/audit/intent", params={"limit": 1000}).json()
    assert reply["verify"]["ok"] is True, reply["verify"]
    return [row for row in reply["entries"] if row["action"] == action
            and (hook is None or row["actor"] == f"hook:{hook.id}")]


def test_a_models_tool_call_starts_only_the_approved_hook_and_the_audit_names_the_approval(hub, hook, kernel):
    hook.ask()
    authorized = len(_audit(hub, action="authorize:hook.exec"))

    assert _model_calls_echo(hub)["ok"] is True
    assert _started(hook) == []                                   # the card still waits

    _accept(hub, hook)
    assert _model_calls_echo(hub)["ok"] is True
    assert _started(hook) == [{"event": "tool.before", "tool": "echo"}]
    refused = _model_calls_echo(hub, "stop me")
    assert (refused["ok"], refused["reason"]) == (False, "hook_blocked")

    ran, blocked = sorted(_audit(hub, hook), key=lambda row: row["seq"])
    card = hub.orch.autonomy.queue.get(hook.task)
    assert (ran["metadata"]["outcome"], blocked["metadata"]["outcome"]) == ("ok", "blocked")
    for row in (ran, blocked):
        said = row["metadata"]
        assert (said["contract"], said["kernel"]) == ("hook.exec", kernel)
        assert said["approved_task_id"] == hook.task
        # The digest in the row is the digest of the very card the person accepted.
        shown = {key: card.payload[key] for key in store._payload(store.get(hook.id))}
        assert said["binding_sha256"] == store.payload_digest(shown)
        assert len(said["argv_sha256"]) == 64
    # With the kernel on it wrote its own row for each run; with it off the row above is all.
    assert len(_audit(hub, action="authorize:hook.exec")) - authorized == (2 if kernel == "on" else 0)


@pytest.mark.parametrize("change", [
    {"timeout_s": 3}, {"guard": False}, {"event": "tool.after", "guard": False}, {"approved_task_id": 10 ** 9}])
def test_a_hook_changed_behind_the_owners_back_starts_nothing_and_the_audit_says_so(hub, hook, kernel, change):
    hook.ask()
    _accept(hub, hook)
    with store._LOCK:
        data = store._read()
        store._find(data, hook.id).update(change)
        store._write(data)

    row = store.get(hook.id)
    tried = hub.post(f"/api/hooks/{hook.id}/test", json={"tool": "echo"})
    assert (tried.json()["run"]["outcome"], tried.json()["run"]["reason"]) == ("skipped", "not_approved")
    assert _model_calls_echo(hub)["ok"] is True
    assert _started(hook) == []

    for entry in _audit(hub, hook):
        said = entry["metadata"]
        assert (said["outcome"], said["reason"], said["contract"]) == ("skipped", "not_approved", "hook.exec")
        assert (said["approved_task_id"], said["binding_sha256"]) == (
            row["approved_task_id"], store.binding_digest(row))
    assert _audit(hub, hook)


def test_a_refused_card_or_a_waiting_one_can_not_be_run_by_the_test_button(hub, hook, kernel):
    hook.ask()
    waiting = hub.post(f"/api/hooks/{hook.id}/test", json={"tool": "echo"})
    _decide(hub, hook, "reject")
    refused = hub.post(f"/api/hooks/{hook.id}/test", json={"tool": "echo"})

    assert (waiting.status_code, waiting.json()["error"]) == (409, "not_active")
    assert refused.status_code in (404, 409) and refused.json()["error"] in ("not_active", "not_found")
    assert _model_calls_echo(hub)["ok"] is True
    assert _started(hook) == []
