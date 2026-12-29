"""H402: a delegated child's command runs in its own worktree, says so on its card, and can change nothing else.

One booted hub serves the file, with a scripted model on loopback, a real repository and the real approval path:
the owner starts a sub-agent over HTTP, its model asks for a command, the owner reads and accepts the card over HTTP,
and the worker runs a real program under the real confinement.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, child_terminal, settings_db, worktrees
from agents.core.codeintel.lsp import confine
from agents.core.memory import session_index
from tests.test_h066_chat_edit_permission import Model

#: CI installs bubblewrap and checks that it works (ci.yml), so there these always run; what the hub does without it is
#: tested everywhere.
requires_child_confinement = pytest.mark.skipif(not child_terminal.available(), reason="bubblewrap cannot create namespaces here")

OWNER = {"X-Admin-Token": "h402-owner"}
IDENTITY = ("-c", "user.email=t@example.invalid", "-c", "user.name=T")
#: What a command of a child tries: its own tree, then everything around it. It prints what each attempt came to.
WRITE = '''import json, os, pathlib, socket, subprocess, sys
project = pathlib.Path(sys.argv[1])
pathlib.Path("made.txt").write_text("made here")
os.makedirs("pkg/new", exist_ok=True)
pathlib.Path("pkg/new/deep.txt").write_text("deep")
os.symlink(project / "app.py", "link.py")
os.symlink(project, "out")
said = {}
def attempt(name, act):
    try:
        act()
        said[name] = "DONE"
    except Exception as exc:
        said[name] = type(exc).__name__
def write(path):
    return lambda: pathlib.Path(path).write_text("ESCAPED")
attempt("absolute", write(project / "app.py"))
attempt("new file", write(project / "planted.py"))
attempt("symlink", write("link.py"))
attempt("symlinked folder", write("out/planted.py"))
attempt("dots", write("../../app.py"))
attempt("beside", write("../planted.py"))
attempt("another folder", write(pathlib.Path(sys.argv[2]) / "planted"))
attempt("pointer", write(".git"))
attempt("hook", write(project / ".git" / "hooks" / "post-checkout"))
attempt("config", write(project / ".git" / "config"))
attempt("network", lambda: socket.create_connection(("127.0.0.1", int(sys.argv[3])), timeout=2))
attempt("reading the project", lambda: (project / "app.py").read_text())
git = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True)
said["branch"] = git("branch", "--show-current").stdout.strip()
said["status"] = git("status", "--short").returncode
said["commit"] = "refused" if git("-c", "user.name=T", "-c", "user.email=t@e.invalid", "commit", "-qam", "x").returncode else "DONE"
said["cwd"] = os.getcwd()
print(json.dumps(said))
'''


def _git(path: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True, timeout=20).stdout.strip()


class Hub:
    def __init__(self, client, orch, app: Path, model):
        self.client, self.orch, self.app, self.model = client, orch, app, model
        self.queue = orch.autonomy_queue

    def child(self, task="look around", **command) -> tuple[dict, list]:
        """The owner starts a sub-agent whose model asks for one command: ``(its answer, the cards it left)``."""
        self.orch.loop_detector.reset()
        before = {task.id for task in self.queue.list(limit=1000)}
        self.model.script = [self.call("terminal_run", {"target": "local-host", **command})]
        self.model.requests.clear()
        answer = self.client.post("/api/subagents/spawn", headers=OWNER, json={"task": task, "agent": "jarvis"})
        assert answer.status_code in (200, 202), answer.text
        return answer.json(), [task for task in self.queue.list(limit=1000) if task.id not in before]

    @staticmethod
    def call(name, args) -> dict:
        return {"tool_calls": [{"id": "c0", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}

    def told(self) -> dict:
        """What the child's model read as the answer to its call."""
        text = [m["content"] for r in self.model.requests for m in r["messages"] if m["role"] == "tool"][-1]
        return json.loads(text[text.index("{"):text.rindex("}") + 1])

    def card(self, ident) -> dict:
        answer = self.client.get(f"/api/autonomy/tasks/{ident}/preview", headers=OWNER)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def go_on(self) -> None:
        """The sub-agents whose requests are all decided go on, as at the hub's next tick, and end their turn."""
        async def tick():
            await self.orch.subagents.resume_decided()
            while self.orch.subagents._background:
                await asyncio.sleep(0.01)

        self.client.portal.call(tick)

    def accept(self, ident):
        """Accept over HTTP, let the worker run it, and answer with its outcome."""
        answer = self.client.post(f"/autonomy/tasks/{ident}/decision", headers=OWNER, json={"action": "accept"})
        assert answer.status_code == 200, answer.text
        self.client.portal.call(lambda: self.orch.autonomy.tick(limit=5, task_id=ident))
        return self.queue.get(ident)


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents import web

    # A random folder name in the path can read as a key, and then a card hides the path it is in.
    before, home = dict(os.environ), tmp_path_factory.mktemp("h402")
    place = Path("/tmp" if os.name == "posix" else home).resolve() / f"h402-{os.getpid()}"
    app = place / "app"
    app.mkdir(parents=True)
    _git(app, "init", "-q", "-b", "main")
    (app / "app.py").write_bytes(b"value = 1\n")
    (app / "write.py").write_text(WRITE, encoding="utf-8", newline="\n")
    (app / "pkg").mkdir()
    (app / "pkg" / "where.py").write_bytes(b"import os; print(os.getcwd())\n")
    _git(app, "add", ".")
    _git(app, *IDENTITY, "commit", "-q", "-m", "base")
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(place),
            "JARVIS_FILE_WRITE_ROOTS": "", "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"], "JARVIS_USER_TOKEN": "h402-user",
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "JARVIS_ACTION_KERNEL": "1", "JARVIS_TERMINAL_TARGETS": "1", "JARVIS_TERMINAL_LOCAL_HOST": "1",
            # The owner's own terminal has another folder: the child's comes from its tree, not from here.
            "JARVIS_TERMINAL_LOCAL_ROOTS": str(home / "workspace"),
        }.items():
            patch.setenv(name, value)
        (home / "workspace").mkdir()
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True, "project_dir": str(app),
                                         # What a sub-agent started from the panel needs to be offered tools that ask.
                                         "internal_actuation": True, "delegate_task": True})
        settings_db.put_category("autonomy", {"subagent_worktrees": True})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            yield Hub(client, web.orch, app, model)
    model.stop()
    shutil.rmtree(place, onexc=lambda fn, path, _: (os.chmod(path, 0o600), fn(path)))
    os.environ.clear()
    os.environ.update(before)


def _state(app: Path) -> tuple:
    """The project as its owner has it: every file's bytes, git's settings and hooks, and what git says changed."""
    files = {str(path.relative_to(app)): path.read_bytes() for path in sorted(app.rglob("*"))
             if path.is_file() and not {".git", ".worktrees"} & set(path.relative_to(app).parts)}
    return files, (app / ".git" / "config").read_bytes(), sorted(os.listdir(app / ".git" / "hooks")), _git(app, "status", "--short")


# ── the whole way: asked in the tree, named on the card, run in the tree and nowhere else ─────────────


@requires_child_confinement
def test_child_command_runs_in_its_tree_and_cannot_write_outside(hub):
    before = _state(hub.app)
    port, elsewhere = hub.model.httpd.server_address[1], hub.app.parent / "elsewhere"
    elsewhere.mkdir()
    answer, cards = hub.child(command=f"python3 write.py {hub.app} {elsewhere} {port}")
    assert answer["status"] == "waiting" and len(cards) == 1, answer
    (card,), tree, branch = cards, Path(answer["worktree"]["path"]), answer["worktree"]["branch"]
    assert tree == hub.app / ".worktrees" / answer["id"] and branch == f"sub/{answer['id']}"
    # The model named no folder; the stored request, which is what the owner approves, names the tree.
    assert card.payload["args"]["cwd"] == str(tree)
    assert (card.payload["child_tree"]["path"], card.payload["child_tree"]["branch"]) == (str(tree), branch)
    # The child has ended its turn: the approval alone ties the command to its tree.
    assert worktrees.bound_child_tree() is None and hub.orch.subagents.stats()["active"] == 0
    assert tree.is_dir()                                       # kept for the command that waits

    done = hub.accept(card.id)
    assert done.status == "done", (done.status, done.result)
    result = done.result["result"]
    said = json.loads(result["stdout"])
    assert result["ok"] is True and said.pop("cwd") == str(tree) and result["branch"] == branch
    assert said.pop("branch") == branch and said.pop("status") == 0 and said.pop("commit") == "refused"
    assert "DONE" not in said.values() and len(said) == 12, said
    assert "no network" in result["confined"]
    assert (tree / "made.txt").read_text() == "made here" and (tree / "pkg" / "new" / "deep.txt").exists()
    assert _state(hub.app) == before and not list(elsewhere.iterdir())
    assert not (hub.app / ".worktrees" / "planted.py").exists()
    assert worktrees.tree_branch(tree) == (hub.app / ".git", branch)      # still the repository's own tree



@requires_child_confinement
def test_every_card_names_the_tree_and_its_branch(hub):
    from agents.cli.chat_prompts import render_card
    from agents.cli.nerva import Context, main
    from agents.core.acp.render import card_tool_call
    from agents.core.approval_commands import request_text
    from agents.core.autonomy import approval_contract
    from agents.core.autonomy.inbox import build_decision_card, build_owner_once_card

    hub.go_on()                                                # what an earlier test decided is no part of this
    answer, (card,) = hub.child(command="python3 where.py", cwd="pkg")
    tree, branch = answer["worktree"]["path"], answer["worktree"]["branch"]
    assert card.payload["args"]["cwd"] == str(Path(tree) / "pkg")          # a folder inside it is the child's to choose
    shown = hub.card(card.id)
    facts = {row["field"]: row["value"] for row in shown["effects"]}
    assert (facts["sub-agent's copy"], facts["branch"], facts["folder in it"]) == (tree, branch, "pkg")
    assert facts["command"] == "python3 where.py" and not [name for name in facts if "hidden" in name]
    assert "can write nothing else on this computer and has no network" in shown["summary"]
    # In a chat the whole request is there, and can be approved there.
    text, code = request_text(hub.orch, approval_contract.view(hub.orch, str(card.id)))
    assert f"on branch {branch}." in text and tree in text and "folder_in_the_copy: pkg\n" in text, text
    assert code and f"/approve {card.id} {code}" in text
    for lang, words in (("en", "Runs in the sub-agent's own copy"), ("ro", "Rulează în copia sub-agentului")):
        said = build_decision_card(card, lang=lang)["text"].replace("\\", "")
        assert words in said and f"{branch}." in said
    assert branch in build_owner_once_card(card, "0" * 32)["text"]
    assert f"Runs in: {tree}\nBranch: {branch}" in json.dumps(card_tool_call(card.to_view()), ensure_ascii=False).replace("\\n", "\n")
    # In the terminal, too, where a long request is cut: `nerva chat` and `nerva approvals list`.
    (row,) = [one for one in hub.client.get("/autonomy/approvals", headers=OWNER).json()["pending"] if one["id"] == card.id]
    said, row = io.StringIO(), {**row, "payload": {**card.payload, "args": {
        **card.payload["args"], "command": "python3 where.py " + "x" * 700}}}
    ctx = Context(environ={}, out=said, err=said, inp=io.StringIO(""),
                  client_factory=lambda env: SimpleNamespace(get=lambda path, **_: {"pending": [row]}))
    render_card(ctx, row)
    assert main(["approvals", "list"], context=ctx) == 0
    assert said.getvalue().count(tree) == said.getvalue().count(f"branch: {branch}\n") == 2, said.getvalue()
    done = hub.accept(card.id)
    assert done.result["result"]["stdout"].strip() == str(Path(tree) / "pkg")

    # The sub-agent goes on in the same tree, and what it asks for next is tied to it again.
    hub.orch.loop_detector.reset()
    hub.model.script = [hub.call("terminal_run", {"target": "local-host", "command": "git diff"})]
    before = {task.id for task in hub.queue.list(limit=1000)}
    hub.go_on()
    (again,) = [task for task in hub.queue.list(limit=1000) if task.id not in before]
    assert again.payload["child_tree"] == card.payload["child_tree"] and again.payload["args"]["cwd"] == tree


@requires_child_confinement
def test_a_file_edits_card_names_the_branch_too(hub):
    hub.orch.loop_detector.reset()
    hub.model.script = [hub.call("file_write", {"path": "new.py", "content": "x = 1\n"})]
    answer = hub.client.post("/api/subagents/spawn", headers=OWNER, json={"task": "write it", "agent": "jarvis"}).json()
    (asked,) = answer["result"]["pending_approvals"]
    facts = {row["field"]: row["value"] for row in hub.card(asked["task_id"])["effects"]}
    assert (facts["tree"], facts["branch"]) == (answer["worktree"]["path"], answer["worktree"]["branch"])


@requires_child_confinement
def test_a_child_that_a_chat_delegated_is_tied_to_its_tree_and_the_chat_lists_what_changed(hub, monkeypatch):
    chat = "h402-chat"
    hub.client.portal.call(hub.orch.new_session, chat)
    hub.orch.loop_detector.reset()
    hub.model.script = [hub.call("delegate_task", {"tasks": [{"goal": "Write the file that the project lacks"}]}),
                        hub.call("terminal_run", {"target": "local-host", "command": "python3 write.py x y 1"})]
    # A model delegates only while the Action Kernel is off (H400), and a command runs only while it is on: the card
    # outlives the restart between them.
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")
    before = {task.id for task in hub.queue.list(limit=1000)}
    answer = hub.client.post("/chat", headers=OWNER, json={"message": "please do it", "session_id": chat})
    assert answer.status_code == 200, answer.text
    (card,) = [task for task in hub.queue.list(limit=1000) if task.id not in before]
    tree, branch = card.payload["child_tree"]["path"], card.payload["child_tree"]["branch"]
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    done = hub.accept(card.id)
    assert done.status == "done" and done.result["result"]["branch"] == branch, done.result
    (row,) = hub.client.get(f"/sessions/{chat}/checkouts", headers=OWNER).json()["checkouts"]
    assert (row["path"], row["branch"], row["via"]) == (tree, branch, ["command"])


@requires_child_confinement
def test_it_stays_shut_in_while_the_owner_restricts_where_programs_connect(hub):
    answer, (card,) = hub.child(command="python3 where.py", cwd="pkg")
    settings_db.put_category("security", {"child_network_hosts": ["example.org"]})
    try:
        done = hub.accept(card.id)
    finally:
        settings_db.put_category("security", {"child_network_hosts": []})
    assert done.result["result"]["stdout"].strip() == str(Path(answer["worktree"]["path"]) / "pkg"), done.result


#: Starts a program that outlives it in a session of its own, and says so once that one runs.
LEAVES = """import os, subprocess, sys, time
subprocess.Popen([sys.executable, "-c", "import time\\nwhile True: open('beat', 'a').write('x'); time.sleep(0.02)"],
                 start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
while not os.path.exists("beat"): time.sleep(0.01)
time.sleep(float(sys.argv[1]))
"""


@requires_child_confinement
@pytest.mark.parametrize("seconds,reason", [("0", None), ("30", "timeout")])
async def test_nothing_that_a_command_started_goes_on_after_it(hub, seconds, reason):
    child = worktrees.create_child_tree(hub.app, f"left-{seconds}")
    tree = Path(child.path)
    (tree / "leaves.py").write_text(LEAVES, encoding="utf-8", newline="\n")
    shell = child_terminal.transport(worktrees.child_tree_facts(child.to_dict()), timeout=20)
    result = await shell.run(["python3", "leaves.py", seconds], timeout=1 if reason else 20)
    assert result.get("reason") == reason and result["ok"] is (reason is None), result
    await asyncio.sleep(0.05)
    size = (tree / "beat").stat().st_size
    await asyncio.sleep(0.15)
    assert size and (tree / "beat").stat().st_size == size


def _shut(hub, name: str, *argv: str, path: str = os.defpath) -> list[str]:
    facts = worktrees.child_tree_facts(worktrees.create_child_tree(hub.app, name).to_dict())
    tree = Path(facts["path"])
    return child_terminal.shut_in(argv, tree=tree, git_dir=Path(facts["git"]), cwd=tree, path=path)


@requires_child_confinement
def test_a_hub_that_runs_as_root_gives_the_command_none_of_its_rights(hub):
    """Root inside could mount the read-only folders again, writable. ``unshare -r`` makes an ordinary user root here."""
    asked = _shut(hub, "root", "sh", "-c", 'id -u; grep CapEff /proc/self/status; mount -o remount,rw,bind "$0" && echo x > "$0/PWNED"',
                  str(hub.app / ".git"))
    done = subprocess.run(["unshare", "-Ur", *asked], capture_output=True, text=True, timeout=20)
    assert not (hub.app / ".git" / "PWNED").exists()
    user, rights = done.stdout.splitlines()
    assert user == "0" and int(rights.split()[1], 16) == 0, done


@requires_child_confinement
def test_a_project_below_a_folder_of_programs_still_runs_and_is_not_writable(hub):
    """As /usr/src/app is: the folder of programs is shown over the place where the project would be hidden."""
    asked = _shut(hub, "below", "sh", "-c", 'echo made > here.txt && echo x > "$0/planted.py"', str(hub.app),
                  path=f"{hub.app.parent}{os.pathsep}{os.defpath}")
    done = subprocess.run(asked, capture_output=True, text=True, timeout=20)
    assert "Read-only file system" in done.stderr and not (hub.app / "planted.py").exists(), done
    assert (hub.app / ".worktrees" / "below" / "here.txt").read_text() == "made\n"


# ── refused before a card exists ──────────────────────────────────────────────────────────────────────


@requires_child_confinement
@pytest.mark.parametrize("asked,reason,words", [
    ({"cwd": "../.."}, "cwd_outside_child_tree", "Leave cwd out"),
    ({"cwd": "{app}"}, "cwd_outside_child_tree", "its own copy of the project"),
    ({"cwd": "~"}, "", ""),                                    # a folder named ~ in the tree, never the home
    ({"target": "isolated-sandbox"}, "child_tree_target", 'Use the target "local-host"'),
    ({"target": "no-such-target"}, "child_tree_target", 'Use the target "local-host"'),
    ({"background_minutes": 5}, "background_unsupported", "timeout"),
])
def test_a_child_asks_for_no_other_place(hub, asked, reason, words):
    asked = {key: value.format(app=hub.app) if isinstance(value, str) else value for key, value in asked.items()}
    answer, cards = hub.child(command="git status", **asked)
    if not reason:
        assert cards[0].payload["args"]["cwd"] == str(Path(answer["worktree"]["path"]) / "~")
        return
    told = hub.told()
    assert cards == [] and told["reason"] == reason and words in told["detail"], told
    # What the child is offered says it before it asks.
    offer = next(tool["function"] for tool in hub.model.requests[0]["tools"] if tool["function"]["name"] == "terminal_run")
    assert offer["parameters"]["properties"]["target"]["enum"] == ["local-host"] and "your own copy" in offer["description"]


def test_without_containment_a_child_has_no_terminal_and_nothing_runs_unconfined(hub, monkeypatch):
    monkeypatch.setattr(confine, "_bwrap", lambda: None)
    monkeypatch.setenv("JARVIS_LSP_REQUIRE_SANDBOX", "0")       # about language servers; it opens nothing here
    answer, cards = hub.child(command="python3 where.py")
    told = hub.told()
    assert cards == [] and told["reason"] == "child_containment_unavailable" and "bubblewrap" in told["detail"]
    assert answer["status"] == "done"


@requires_child_confinement
def test_containment_that_is_gone_by_the_approval_runs_nothing(hub, monkeypatch):
    answer, (card,) = hub.child(command="python3 write.py x y 1")
    monkeypatch.setattr(confine, "_bwrap", lambda: None)
    monkeypatch.setenv("JARVIS_LSP_REQUIRE_SANDBOX", "0")
    done = hub.accept(card.id)
    assert "child_containment_unavailable" in json.dumps(done.result), done.result
    assert not (Path(answer["worktree"]["path"]) / "made.txt").exists()


# ── the tree of the card is the tree of the run ───────────────────────────────────────────────────────


def _remove(app, tree, branch):
    _git(app, "worktree", "remove", "--force", str(tree))


def _again(app, tree, branch):
    _remove(app, tree, branch)
    _git(app, "worktree", "add", "-q", str(tree), branch)


def _other_branch(app, tree, branch):
    _git(tree, "switch", "-qc", f"{branch}-other")


def _link(app, tree, branch):
    shutil.move(tree, f"{tree}-moved")
    tree.symlink_to(app)


def _own_repository(app, tree, branch):
    (tree / ".git").unlink()
    _git(tree, "init", "-q", "-b", branch)


@requires_child_confinement
@pytest.mark.parametrize("change", [_remove, _again, _other_branch, _link, _own_repository])
def test_a_tree_that_changed_since_it_was_asked_for_runs_nothing(hub, change):
    before = _state(hub.app)
    answer, (card,) = hub.child(command="python3 write.py x y 1")
    tree = Path(answer["worktree"]["path"])
    change(hub.app, tree, answer["worktree"]["branch"])
    done = hub.accept(card.id)
    told = json.dumps(done.result)
    assert "child_tree_changed" in told and "Nothing ran" in told, done.result
    assert not (tree / "made.txt").exists() and _state(hub.app) == before
    if tree.is_symlink():
        tree.unlink()


# ── who gets a tree while the Action Kernel is on ─────────────────────────────────────────────────────


@pytest.mark.parametrize("mode,origin", [("ask", "generated"), ("off", "generated"), ("auto", "external")])
def test_the_kernel_still_refuses_a_tree_that_the_owner_did_not_leave_to_it(hub, monkeypatch, mode, origin):
    from agents.core.action_origin import bind_action_origin, reset_action_origin

    monkeypatch.setattr(hub.orch.autonomy.policy, "mode", mode)

    async def spawn():
        token = bind_action_origin(origin)
        try:
            return await hub.orch.subagents.spawn("look", agent="jarvis")
        finally:
            reset_action_origin(token)

    answer = hub.client.portal.call(spawn)
    assert answer["result"]["error"] == "worktree_unavailable" and "did not grant" in answer["result"]["detail"]


# ── the guardian reads the folder, and only a request the hub made so ─────────────────────────────────


@requires_child_confinement
def test_the_guardian_is_shown_the_tree_and_refuses_a_binding_the_hub_did_not_make(hub):
    from agents.core.autonomy.smart_approvals import terminal_args

    _answer, (card,) = hub.child(command="git log")
    def view(payload):
        return {"task_id": card.id, "tool": "terminal_run", "args": {"kind": card.kind, "payload": payload}}

    assert terminal_args(view(card.payload))["cwd"] == card.payload["child_tree"]["path"]
    for forged in ({"path": "/"}, {**card.payload["child_tree"], "network": "on"}, None):
        assert terminal_args(view({**card.payload, "child_tree": forged})) is None
        assert child_terminal.current(forged) is False
