"""H406: each model is told, in the form it was trained on, the edit that Nerva's own editor takes, and what it
is told works in a repository with uncommitted work, which stays as it was.

The prompt and the tool list are the ones the tool loop gives the model. The model of these tests does what that
text says and nothing else: it reads the form it is told of, sends an edit in it, and the approved card runs.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from agents.core import project_context
from agents.core.agent_runtime import AgentToolRuntime
from agents.core.file_tools import FileScope, FileTools, SnapshotStore, register_file_tools
from agents.core.llm.request_context import session_scope
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from agents.core.tool_rpc import ToolRPCServer, offer_for_model
from agents.core.verify import coding, config, evidence, workspace

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
V4A = ["gpt-5-codex", "openai/gpt-5.1", "o3", "gpt-oss:120b"]
REPLACE = ["claude-sonnet-4", "qwen3-coder:30b", "some-model-nobody-knows", "egpt-tuned-llama"]
SHOP = "def total(items):\n    return sum(items)\n\n\ndef count(items):\n    return len(items)\n"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A git repository with one changed, one staged and one new file beside the one to edit."""
    root = tmp_path / "files" / "shop"
    root.mkdir(parents=True)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(root.parent))
    monkeypatch.setattr(config, "path", lambda: tmp_path / "verify.json")
    evidence.set_db_path(tmp_path / "evidence.db")
    workspace.forget()
    for name, text in {"pyproject.toml": "[tool.pytest.ini_options]\n", "shop.py": SHOP, "changed.py": "a = 1\n",
                       "staged.py": "b = 1\n"}.items():
        (root / name).write_bytes(text.encode())
    if shutil.which("git"):
        git(root, "init", "-q", "-b", "main", ".")
        git(root, "add", ".")
        git(root, "commit", "-q", "-m", "begin")
        (root / "staged.py").write_bytes(b"b = 2\n")
        git(root, "add", "staged.py")
        (root / "changed.py").write_bytes(b"a = 2\n")
        (root / "new.py").write_bytes(b"c = 1\n")
    yield root
    evidence.set_db_path(None)
    workspace.forget()


def git(root, *args) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@x", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True).stdout.decode()


class Hub:
    """The tool server with the real file tools, and the loop that offers them to a model."""

    def __init__(self, root, tmp_path):
        self.root, self.cards, self.approved = root, [], object()
        self.server = ToolRPCServer(enqueue=self._card,
                                    execution_context_check=lambda context, _task: context is self.approved)
        register_file_tools(self.server, FileTools(FileScope([root.parent]), snapshots=SnapshotStore(tmp_path / "snaps")),
                            enabled=True)
        self.runtime = AgentToolRuntime(self.server, enabled=lambda: True,
                                        guidance_context=lambda _agent: {"surface": "web"})

    def _card(self, agent, kind, title, payload=None, **_more):
        self.cards.append(SimpleNamespace(id=len(self.cards) + 1, kind=kind, payload=payload, status="approved",
                                          decided_by="owner", agent=agent))
        return len(self.cards)

    def turn(self, model, answer):
        """One turn of *model*; ``answer(told, tools)`` gives the arguments of its ``file_patch`` call."""
        seen = {}

        class Backend:
            supports_tools = True

            async def generate_tool_turn(self, **asked):
                if "told" in seen:
                    seen["result"] = asked["messages"][-1]["content"]
                    return ToolTurn(content="I stop here.")
                seen.update(told=asked["messages"][0]["content"], tools={t.name: t for t in asked["tools"]})
                args = answer(seen["told"], seen["tools"])
                return ToolTurn(content="", tool_calls=[ToolCall(id="c1", name="file_patch", arguments=args,
                                                                 raw_arguments=json.dumps(args))])

        async def go():
            token = project_context.bind()
            try:
                with session_scope("s1"):
                    await asyncio.to_thread(coding.prewarm, "s1", str(self.root))
                    project_context.begin_turn("s1", workdir=str(self.root))
                    return await self.runtime.run_result(agent_id="jarvis", backend=Backend(), model=model, prompt="edit it",
                                                         system="sys", max_tokens=64, temperature=0.0)
            finally:
                project_context.reset(token)

        seen["reply"] = asyncio.run(go()).reply
        return seen

    def approve(self) -> dict:
        return asyncio.run(self.server.execute(self.cards[-1], execution_context=self.approved))


def edit_line(told) -> str:
    (line,) = re.findall(r"^- Edit format: .*$", told, re.M)
    return line


def obey(told, path, old, new) -> dict:
    """The edit of a model that knows only what it was told: the arguments the line names, in the form it shows."""
    named = re.findall(r"`(\w+)`", edit_line(told).split("`file_patch`", 1)[1])
    if "patch" in named:
        assert "*** Begin Patch" in edit_line(told)
        return {"path": path, "patch": "\n".join(["*** Begin Patch", f"*** Update File: {path}", "@@", *(f"-{x}" for x in old.split("\n")),
                                                 *(f"+{x}" for x in new.split("\n")), "*** End Patch"])}
    assert {"old_text", "new_text"} <= set(named)
    return {"path": path, "old_text": old, "new_text": new}


@needs_git
@pytest.mark.parametrize("model", V4A + REPLACE)
def test_the_form_each_model_is_told_is_taken_in_a_repository_with_uncommitted_work(repo, tmp_path, model):
    hub = Hub(repo, tmp_path)
    before = {p.name: p.read_bytes() for p in repo.iterdir() if p.is_file()} | {"index": (repo / ".git" / "index").read_bytes()}
    seen = hub.turn(model, lambda told, _tools: obey(told, str(repo / "shop.py"), "    return sum(items)", "    return sum(items) + 1"))
    assert "- Status: 1 staged, 1 modified, 1 untracked" in seen["told"]
    assert ("patch" in hub.cards[0].payload["args"]) is (model in V4A)
    # The tool list says the same as the prompt.
    assert ("patch" in seen["tools"]["file_patch"].input_schema["properties"]) is (model in V4A)

    done = hub.approve()
    assert done["status"] == "ok" and done["result"]["fuzzy_matched"] is False, done
    assert (repo / "shop.py").read_text(encoding="utf-8") == SHOP.replace("sum(items)", "sum(items) + 1")
    after = {p.name: p.read_bytes() for p in repo.iterdir() if p.is_file()} | {"index": (repo / ".git" / "index").read_bytes()}
    assert {name for name in after if after[name] != before.get(name)} == {"shop.py"}
    assert git(repo, "status", "--porcelain").splitlines() == [" M changed.py", " M shop.py", "M  staged.py", "?? new.py"]


@needs_git
def test_a_file_that_changed_while_the_card_waited_is_not_patched_somewhere_else(repo, tmp_path):
    hub = Hub(repo, tmp_path)
    hub.turn("gpt-5-codex", lambda told, _tools: obey(told, str(repo / "shop.py"), "    return sum(items)", "    return 0"))
    mine = SHOP.replace("sum(items)", "sum(x for x in items)")
    (repo / "shop.py").write_text(mine, encoding="utf-8")
    assert hub.approve()["reason"] == "patch_not_found" and (repo / "shop.py").read_text(encoding="utf-8") == mine


def test_a_file_with_windows_line_ends_keeps_them(repo, tmp_path):
    (repo / "shop.py").write_bytes(SHOP.replace("\n", "\r\n").encode())
    hub = Hub(repo, tmp_path)
    patch = "*** Begin Patch\n@@\n def total(items):\n-    return sum(items)\n+    return 0\n*** End Patch"
    hub.turn("gpt-5", lambda *_: {"path": str(repo / "shop.py"), "patch": patch})
    assert hub.approve()["status"] == "ok"
    assert (repo / "shop.py").read_bytes() == SHOP.replace("sum(items)", "0").replace("\n", "\r\n").encode()


BODY = "@@\n-    return sum(items)\n+    return 0\n"


@pytest.mark.parametrize("patch, reason, says", [
    (f"*** Begin Patch\n*** Update File: shop.py\n{BODY}*** Update File: changed.py\n@@\n-a = 2\n+a = 3\n*** End Patch",
     "patch_names_other_file", "one call for each file"),
    (f"*** Begin Patch\n*** Update File: changed.py\n{BODY}*** End Patch", "patch_names_other_file", "changed.py"),
    (f"*** Begin Patch\n*** Update File: ../other/shop.py\n{BODY}*** End Patch", "patch_names_other_file", "other/shop.py"),
    ("*** Begin Patch\n*** Add File: more.py\n+x = 1\n*** End Patch", "patch_adds_file", "file_write"),
    (f"*** Begin Patch\n*** Update File: shop.py\n{BODY}*** Delete File: changed.py\n*** End Patch", "patch_deletes_file", "file_delete"),
    (f"*** Begin Patch\n*** Update File: shop.py\n*** Move to: store.py\n{BODY}*** End Patch", "patch_moves_file", "file_write"),
    (f"--- a/changed.py\n+++ b/changed.py\n{BODY}", "patch_names_other_file", "changed.py"),
    (f"--- a/shop.py\n+++ b/shop.py\n{BODY}--- a/changed.py\n+++ b/changed.py\n@@\n-a = 2\n+a = 3\n", "patch_names_other_file", "changed.py"),
    (f" *** Update File: changed.py\n{BODY}", "patch_names_other_file", "changed.py"),
    ("*** Begin Patch\n@@\n+x = 1\n*** End Patch", "invalid_v4a_patch", "where"),
    ("*** Begin Patch\n@@\ndef total(items):\n-    return sum(items)\n+    return 0\n*** End Patch", "invalid_v4a_patch", "begin"),
])
def test_a_patch_that_would_not_do_what_it_says_is_refused_before_a_card(repo, tmp_path, patch, reason, says):
    hub, before = Hub(repo, tmp_path), {p.name: p.read_bytes() for p in repo.iterdir() if p.is_file()}
    seen = hub.turn("gpt-5-codex", lambda *_: {"path": str(repo / "shop.py"), "patch": patch})
    assert hub.cards == [] and reason in seen["result"] and says in seen["result"], seen["result"]
    assert {p.name: p.read_bytes() for p in repo.iterdir() if p.is_file()} == before


@pytest.mark.parametrize("header", ["shop.py", "./shop.py", "shop/shop.py", "SAME", "shop.py\n", "a unified diff"])
def test_a_patch_that_names_its_own_file_is_taken_however_it_is_written(repo, tmp_path, header):
    named = str(repo / "shop.py") if header == "SAME" else header
    patch = (f"*** Begin Patch\n*** Update File: {named}\n{BODY}*** End of File\n*** End Patch\n\n" if header != "a unified diff"
             else "diff --git a/shop.py b/shop.py\n--- a/shop.py\n+++ b/shop.py\n@@ -1,3 +1,3 @@\n def total(items):\n"
                  "-    return sum(items)\n+    return 0\n \n")
    hub = Hub(repo, tmp_path)
    hub.turn("gpt-5-codex", lambda *_: {"path": str(repo / "shop.py"), "patch": patch})
    assert hub.approve()["status"] == "ok" and "return 0" in (repo / "shop.py").read_text(encoding="utf-8")


def test_a_patch_for_another_file_of_the_same_name_is_refused_when_it_runs(repo, tmp_path):
    """The card holds a path that is read from the file root; only then is it known which file it is."""
    hub = Hub(repo, tmp_path)
    (repo.parent / "top.py").write_text(SHOP, encoding="utf-8")
    hub.turn("gpt-5", lambda *_: {"path": "top.py", "patch": f"*** Begin Patch\n*** Update File: lib/top.py\n{BODY}*** End Patch"})
    assert hub.approve()["reason"] == "patch_names_other_file"
    assert (repo.parent / "top.py").read_text(encoding="utf-8") == SHOP


@needs_git
def test_a_repository_whose_git_cannot_be_read_still_gets_its_facts_and_its_form(repo, tmp_path):
    with (repo / ".git" / "config").open("a", encoding="utf-8") as handle:
        handle.write('[filter "lfs"]\n\tclean = git-lfs clean -- %f\n')
    hub = Hub(repo, tmp_path)
    seen = hub.turn("qwen3-coder", lambda told, _tools: obey(told, str(repo / "shop.py"), "    return sum(items)", "    return 0"))
    assert "Git: not read (its git config sets filter.lfs.clean" in seen["told"] and "- Verify: pytest" in seen["told"]
    assert "- Status:" not in seen["told"] and hub.approve()["status"] == "ok"


def test_without_the_editor_and_with_somebody_elses_the_line_does_not_promise_it():
    assert coding.edit_format_line("gpt-5", frozenset({"file_write"})) == coding.SINGLE_EDITOR_LINE
    foreign = coding.edit_format_line("gpt-5", frozenset({"file_write", "apply_patch"}))
    assert "`apply_patch`" in foreign and "file_patch" not in foreign
    only = coding.edit_format_line("claude-x", frozenset({"file_patch"}))
    assert "`file_patch`" in only and "file_write" not in only
    with offer_for_model("claude-x"):         # the turn moved to another model and keeps this tool list
        assert "`patch`" not in coding.edit_format_line("gpt-5", frozenset({"file_patch"}))
