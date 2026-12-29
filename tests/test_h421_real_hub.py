"""H421 with the hub a person runs: a task asked for in a chat, one card, another agent's program, and its answer in that chat."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agents.core.outside_agents import confined
from tests.support.fake_openai_server import FakeOpenAIServer
from tests.support.rehearsal_hub import REPO, rehearsal

PROGRAM = Path(__file__).with_name("support") / "acp_agent.py"
TASK = "tool edit Write the greeting :: greeting.txt\nwrite greeting.txt hello\nask execute Run it :: python greeting.py\nsay I wrote greeting.txt."

pytestmark = [pytest.mark.timeout(300),
              pytest.mark.skipif(confined() is not None, reason=f"this computer cannot shut a program in: {confined()}")]


def git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=folder, check=True,
                          capture_output=True, text=True).stdout.strip()


def until(hub, look, seconds: float = 120):
    end = time.monotonic() + seconds
    while not (found := look()):
        if time.monotonic() > end:
            print(json.dumps([hub.json("GET", "/api/outside-agents")["runs"], hub.json("GET", "/autonomy/tasks")["tasks"][:2]], indent=1))
            raise AssertionError(hub.last_lines())
        time.sleep(0.2)
    return found


def test_a_task_asked_for_in_a_chat_is_done_by_another_agent_after_one_card(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    git(project, "init", "-q", "-b", "main")
    (project / "readme.txt").write_text("a project\n", encoding="utf-8")
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", "start")
    with FakeOpenAIServer() as model, rehearsal(tmp_path, model=model, seconds=280) as hub:
        with (hub.data / ".env").open("a", encoding="utf-8") as env:
            env.write(f"JARVIS_FILE_TOOLS=1\nJARVIS_FILE_ROOTS={project}\nJARVIS_ACTION_KERNEL=1\n")
        hub.start()
        hub.json("PUT", "/api/admin/settings/system", {"values": {"autonomy_tick": 15}})
        hub.json("PUT", "/api/admin/settings/llm", {"values": {"project_dir": str(project), "tool_loop_enabled": True}})

        # With no agent added, the model is offered no such tool.
        hub.json("POST", "/chat", {"message": "Hello"})
        assert "outside_agent" not in json.dumps([row["body"].get("tools") for row in model.requests])
        added = hub.json("PUT", "/api/outside-agents/probe", {
            "command": [sys.executable, str(PROGRAM)], "hosts": ["api.example.com"], "folders": [str(REPO / "tests" / "support")]})
        assert added["name"] == "probe" and hub.json("GET", "/api/outside-agents")["problem"] == ""

        call = {"name": "outside_agent", "arguments": json.dumps({"agent": "probe", "task": TASK})}
        model.tool_choice = lambda payload: None if any(row.get("role") == "tool" for row in payload["messages"]) else {
            "index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call-1", "type": "function", "function": call}]}}
        asked = len(model.requests)
        hub.json("POST", "/chat", {"message": "Let the other agent write a greeting"})
        offered = next(tool["function"] for row in model.requests[asked:] for tool in row["body"].get("tools") or []
                       if tool["function"]["name"] == "outside_agent")
        assert offered["parameters"]["properties"]["agent"]["enum"] == ["probe"]
        chat = hub.json("GET", "/sessions/page")["sessions"][0]["id"]
        card = until(hub, lambda: next((row for row in hub.json("GET", "/autonomy/tasks?status=blocked")["tasks"]
                                        if row["kind"] == "toolrpc.outside_agent"), None))
        shown = {row["field"]: row["value"] for row in hub.json("GET", f"/api/autonomy/tasks/{card['id']}/preview")["effects"]}
        assert shown["agent"] == "probe" and str(PROGRAM) in shown["program"] and shown["may reach"] == "api.example.com"
        assert "write greeting.txt hello" in shown["task"] and hub.json("GET", "/api/outside-agents")["runs"] == []
        assert git(project, "branch", "--list", "sub/*") == ""          # nothing has started

        hub.json("POST", f"/autonomy/tasks/{card['id']}/decision", {"action": "accept"})
        run = until(hub, lambda: next((row for row in hub.json("GET", "/api/outside-agents")["runs"] if row["status"] == "done" and row["files"]), None))
        assert run["files"] == ["greeting.txt"] and "I wrote greeting.txt." in run["answer"]
        assert git(project, "show", f"{run['branch']}:greeting.txt") == "hello" and not (project / "greeting.txt").exists()
        events = hub.json("GET", f"/api/subagents/{run['id']}/transcript")["events"]
        assert [row["type"] for row in events] == ["start", "runtime", "tool", "tool", "tool", "permission", "end"]

        told = until(hub, lambda: next((turn["content"] for turn in hub.json("GET", f"/sessions/{chat}/transcript")["turns"]
                                        if "I wrote greeting.txt." in turn["content"]), None))
        assert told.startswith("probe has finished the task") and "1 file (greeting.txt)" in told and "\n> " in told
        # The hub is ended in the middle of a run: the program ends with it, and the next start tells of it once.
        status, answer = hub.request("POST", "/api/outside-agents/probe/run", {"task": "child 271\nwait 271"})
        began = json.loads(answer)
        assert status == 202 and began["ok"], began
        until(hub, lambda: "sleep 271" in ps())
        hub.kill()
        end = time.monotonic() + 20
        while "sleep 271" in ps():
            assert time.monotonic() < end, "the program outlived the hub"
            time.sleep(0.1)
        hub.start()
        status, answer = hub.request("GET", f"/api/outside-agents/runs/{began['id']}")
        assert status == 200 and json.loads(answer)["agent"] == "probe"
        assert {row["host"] for row in hub.outgoing()} <= {"openaipublic.blob.core.windows.net"}      # the token counter's words


def ps() -> str:
    return subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True, check=True).stdout
