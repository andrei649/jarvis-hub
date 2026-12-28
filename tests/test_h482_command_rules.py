"""H482: a class of terminal command stops asking only when the owner says so, and the rules
the hub proposes come from the owner's own approvals as the signed audit log records them.

One booted hub serves the file. Commands are proposed the way a chat turn does, through the
hub's own tool server, queue, worker, kernel and ledger, and answered over HTTP or with the
``nerva`` command. The programs they run are small scripts that write down their arguments.
"""
from __future__ import annotations

import io
import json
import os
import shlex
import sys
import urllib.error
import urllib.parse

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, settings_db
from agents.core.action_origin import bind_action_origin, reset_action_origin
from agents.core.approval_outcomes import (
    bind_approval_turn,
    close_approval_turn,
    open_approval_turn,
)
from agents.core.autonomy.command_rules import CommandRuleRefused, parse_pattern
from agents.core.commands import Principal
from agents.core.memory import session_index
from agents.core.permission_ledger import CHAT_EDITS_PER_MINUTE, COMMAND_RULE, PermissionLedger
from agents.core.security import anchor
from tests.platform_marks import helper_program_posix
from tests.test_h066_chat_edit_permission import Model

OWNER = {"X-Admin-Token": "h482-owner"}
USER = {"X-User-Token": "h482-user"}
WEB_OWNER = Principal(channel="web", admin=True)
RULES = "/api/permissions/command-rules"
PROGRAMS = ("cargo", "npm", "git", "pytest", "make", "python", "rm", "uv")


class Hub:
    def __init__(self, client, orch, root, log, model):
        self.client, self.orch, self.root, self.log, self.model = client, orch, root, log, model
        self.queue, self.worker, self.ledger = orch.autonomy_queue, orch.autonomy, orch.permission_ledger

    def turn(self, call, *, session="chat-a", who=WEB_OWNER, origin="generated"):
        cp = self.orch.checkpoints

        async def run():
            snapshot = cp.clock_snapshot(session)
            context = open_approval_turn(
                session_id=session, session_instance=snapshot.instance_id, principal=who,
                session_is_live=lambda sid, instance: cp.clock_snapshot(sid).instance_id == instance)
            token, bound = bind_approval_turn(context), bind_action_origin(origin)
            try:
                return await call()
            finally:
                reset_action_origin(bound)
                close_approval_turn(context, token)

        return self.client.portal.call(run)

    def run(self, command, *, cwd=None, target="local-host", agent="jarvis", **turn):
        """Propose *command*; the tool's answer."""
        args = {"target": target, "command": command, **({"cwd": str(cwd)} if cwd else {})}
        return self.turn(lambda: self.orch.tool_rpc.handle(
            {"tool": "terminal_run", "args": args}, actor=agent), **turn)

    def propose(self, command):
        """Only the intake half: the task is let through or held, and has not run."""
        async def intake():
            return self.orch.tool_rpc._tools["terminal_run"]["gated_intake"](
                "jarvis", {"target": "local-host", "command": command})
        return self.turn(intake)

    def tick(self, task_id):
        async def run():
            return await self.worker.tick(limit=1, task_id=task_id)
        return self.client.portal.call(run)

    def decide(self, task_id, action="accept"):
        answer = self.client.post(f"/autonomy/tasks/{task_id}/decision", headers=OWNER, json={"action": action})
        assert answer.status_code == 200, answer.text
        if action == "accept":
            self.tick(task_id)
        return self.queue.get(task_id)

    def asks(self, command, **turn):
        answer = self.run(command, **turn)
        assert answer["reason"] == "approval_required", (command, answer)
        return answer["task_id"]

    def approve_by_hand(self, *commands, **turn):
        for command in commands:
            assert self.decide(self.asks(command, **turn)).status == "done"

    def state(self):
        answer = self.client.get(RULES, headers=OWNER)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def suggested(self):
        found = self.state()["suggestions"]
        assert found["audited"] is True
        return {item["pattern"]: item for item in found["items"]}

    def ask_rule(self, pattern, **more):
        return self.client.post(RULES, headers=OWNER, json={"pattern": pattern, **more})

    def allow(self, pattern, **more):
        asked = self.ask_rule(pattern, **more)
        assert asked.status_code == 200, asked.text
        assert self.decide(asked.json()["task_id"]).status == "done"
        return next(rule for rule in self.state()["rules"] if rule["pattern"] == pattern)

    def ran(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def nerva(self, *words):
        """The command line, against this hub."""
        from agents.cli.client import HubClient
        from agents.cli.nerva import Context, main

        def opener(request, timeout=None):
            address = urllib.parse.urlsplit(request.full_url)
            reply = self.client.request(request.get_method(), address.path, content=request.data,
                                        headers={**OWNER, "Content-Type": "application/json"})
            body = io.BytesIO(reply.content)
            if reply.status_code >= 400:
                raise urllib.error.HTTPError(request.full_url, reply.status_code, "refused", {}, body)
            return body

        out, err = io.StringIO(), io.StringIO()
        code = main(list(words), context=Context(environ={}, out=out, err=err, inp=io.StringIO(""),
                                                 client_factory=lambda _env: HubClient(opener=opener)))
        return code, out.getvalue(), err.getvalue()


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    from agents import web

    before, home = dict(os.environ), tmp_path_factory.mktemp("h482")
    root, tools, log = home / "work", home / "bin", home / "ran.jsonl"
    for folder in (root / "sub", root / "other", tools):
        folder.mkdir(parents=True)
    for name in PROGRAMS:
        script = tools / name
        script.write_text(f"#!{sys.executable}\nimport json, sys\n"
                          f"open({str(log)!r}, 'a').write(json.dumps([{name!r}, *sys.argv[1:]]) + '\\n')\n"
                          "print('ran', *sys.argv[1:])\n", encoding="utf-8")
        script.chmod(0o755)
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_ADMIN_TOKEN": "h482-owner", "JARVIS_USER_TOKEN": "h482-user",
            "JARVIS_TERMINAL_TARGETS": "1", "JARVIS_TERMINAL_LOCAL_HOST": "1", "JARVIS_ACTION_KERNEL": "1",
            "JARVIS_TERMINAL_LOCAL_ROOTS": str(root), "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "",
            "ANTHROPIC_API_KEY": "", "JARVIS_KEY_DIR": str(home / "keys"), "JARVIS_SMART_APPROVAL_DENY": "",
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")     # else shared by a whole test run
        # An audit log of its own: another hub of this test run signed the shared one with another key.
        patch.setattr(anchor.IntentLog.__init__, "__defaults__", (home / "intent_log.json", None))
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            started = Hub(client, web.orch, root, log, model)
            client.portal.call(web.orch.new_session, "chat-a")
            answer = client.post("/chat", headers=OWNER, json={"message": "hello", "session_id": "chat-a"})
            assert answer.status_code == 200, answer.text
            yield started
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def hub(booted):
    """The hub as it booted: no rule, no card, no terminal history, the mode on auto."""
    booted.worker.policy.mode = "auto"
    booted.orch.loop_detector.reset()
    booted.log.write_text("", encoding="utf-8")
    booted.model.script.clear()
    with booted.ledger._lock:
        booted.ledger._conn.execute("DELETE FROM grant_uses")
        booted.ledger._conn.execute("DELETE FROM grants")
        booted.ledger._conn.commit()
    with booted.queue._lock:      # as on a hub where the owner approved nothing yet
        booted.queue._conn.execute("UPDATE tasks SET kind='done.before', status='failed' WHERE kind IN "
                                   "('toolrpc.terminal_run', 'permission.grant')")
        booted.queue._conn.commit()
    yield booted
    booted.worker.policy.mode = "auto"


# ── the whole way: approvals, a suggestion, a card, a rule ───────────────────


@helper_program_posix
def test_repeated_approvals_propose_one_narrow_rule_and_only_the_owners_answer_puts_it_in_force(hub):
    hub.approve_by_hand("cargo test parser", "cargo test lexer")
    assert hub.suggested() == {}                                    # twice is not a habit
    hub.approve_by_hand("cargo test --release parser", "cargo test printer")
    item = hub.suggested()["cargo test *"]
    assert (item["times"], item["target"], item["agent"], item["folder"]) == (
        3, "local-host", "jarvis", str(hub.root))
    assert sorted(item["examples"]) == ["cargo test lexer", "cargo test parser", "cargo test printer"]
    assert list(hub.suggested()) == ["cargo test *"]

    hub.asks("cargo test parser")                                   # looking at it changed nothing
    assert hub.state()["rules"] == [] == hub.state()["waiting"]
    code, out, err = hub.nerva("approvals", "suggest", "--apply", "1")
    assert (code, err) == (0, ""), err
    card = hub.state()["waiting"][0]
    task = hub.queue.get(card["task_id"])
    assert (task.kind, task.status, task.risk_tier) == ("permission.grant", "blocked", 3)
    assert task.title == (f"Run `cargo test *` without asking, for jarvis on local-host, only in {hub.root}, until "
                          "you revoke it. The * is any further words that are not options.")
    assert task.title in out and f"approvals accept {task.id}" in out
    hub.asks("cargo test parser")                                   # a card is not an answer
    assert hub.state()["rules"] == [] and hub.suggested() == {}     # asked once, not offered again

    assert hub.decide(task.id).status == "done"
    before = len(hub.ran())
    answer = hub.run("cargo test codegen")
    assert answer["ok"] is True and answer["result"]["stdout"] == "ran test codegen\n", answer
    assert hub.ran()[before:] == [["cargo", "test", "codegen"]]
    done = hub.queue.get(answer["task_id"])
    assert (done.status, done.decided_by, done.decision, done.attempts) == ("done", "command_rule", "command-rule", 1)
    assert not done.human_decision                                  # never recorded as the owner's word
    recorded = hub.orch.intent_log.list(limit=60)
    assert any(e["action"] == "autonomy.command_rule.allowed" and e["metadata"]["task_id"] == done.id
               for e in recorded) and hub.orch.intent_log.verify()["ok"]
    hub.tick(done.id)
    assert len(hub.ran()) == before + 1                             # one effect


@helper_program_posix
def test_three_spellings_of_one_approved_command_are_one_reviewable_rule(hub, monkeypatch):
    """H020: a path in front of the program, quotes and spaces do not make another command, neither
    for a yes nor for a no, and asking what would happen files and changes nothing."""
    monkeypatch.setattr("agents.core.autonomy.command_rules.STANDARD_FOLDERS", (f"{hub.root.parent / 'bin'}/",))
    spelled = ["cargo test parser", f"{hub.root.parent / 'bin'}/cargo test  parser", "c''argo \"test\" parser"]
    hub.approve_by_hand(*spelled)
    assert hub.ran() == [["cargo", "test", "parser"]] * 3
    item = hub.suggested()["cargo test parser"]
    assert item["times"] == 3 and sorted(item["examples"]) == sorted(spelled)
    assert list(hub.suggested()) == ["cargo test parser"]

    before = len(hub.queue.list(limit=500)), hub.state(), hub.ran()
    code, out, _err = hub.nerva("approvals", "test", "c''argo test parser")
    assert code == 0 and "reads as: cargo test parser" in out and "QUEUE" in out
    assert "no command rule in force covers it" in out and "nerva approvals allow 'cargo test *'" in out
    assert (len(hub.queue.list(limit=500)), hub.state(), hub.ran()) == before     # nothing filed, changed or run

    rule = hub.allow("cargo test *")
    _code, out, _err = hub.nerva("approvals", "test", "cargo  test 'lexer'")
    assert f"rule {rule['id'][:8]}: cargo test *" in out and str(hub.root) in out
    assert hub.run("cargo  test 'lexer'")["ok"] is True                            # and so it does
    found = json.loads(hub.nerva("approvals", "test", "cargo test lexer", "--json")[1])
    assert [row["id"] for row in found["rules"]] == [rule["id"]] and found["normalized"] == ["cargo test lexer"]
    # The rule is for the command as it is written: with a path in front it is another program file, and asks.
    path = f"{hub.root.parent / 'bin'}/cargo test lexer"
    assert "no command rule in force covers it" in hub.nerva("approvals", "test", path)[1]
    hub.asks(path)
    worker = hub.worker.policy
    monkeypatch.setattr(worker, "mode", "ask")
    out = hub.nerva("approvals", "test", "cargo test lexer")[1]
    assert "not used now, so it asks" in out


@helper_program_posix
def test_a_no_to_one_spelling_counts_for_all_of_them(hub, monkeypatch):
    monkeypatch.setattr("agents.core.autonomy.command_rules.STANDARD_FOLDERS", (f"{hub.root.parent / 'bin'}/",))
    hub.approve_by_hand("cargo test a", "cargo test b", "cargo test c")
    assert "cargo test *" in hub.suggested()
    hub.decide(hub.asks(f"{hub.root.parent / 'bin'}/cargo test nightly"), "reject")
    assert hub.suggested() == {}


@helper_program_posix
def test_a_declined_suggestion_and_a_revoked_rule_are_not_offered_again(hub):
    hub.approve_by_hand(*["npm run lint"] * 3)
    item = hub.suggested()["npm run lint"]                          # always the same: no star at all
    task_id = hub.ask_rule(item["pattern"], folder=item["folder"]).json()["task_id"]
    assert hub.decide(task_id, "reject").status == "rejected"
    assert hub.suggested() == {} and hub.state()["rules"] == []
    hub.asks("npm run lint")
    rule = hub.allow("npm run lint")                                # by hand the owner still may
    assert hub.run("npm run lint")["ok"] is True
    assert hub.client.post(f"/api/permissions/{rule['id']}/revoke", headers=OWNER).status_code == 200
    hub.asks("npm run lint")
    assert hub.suggested() == {}


@helper_program_posix
def test_git_push_can_stop_asking_and_a_forced_or_deleting_push_still_asks(hub):
    """"push", "stash" and "refresh" end like the name of a shell and are none."""
    hub.approve_by_hand(*["git push origin main"] * 3)
    assert list(hub.suggested()) == ["git push origin main"]
    hub.allow("git push *")
    assert hub.run("git push origin topic")["ok"] is True
    assert hub.ran()[-1] == ["git", "push", "origin", "topic"]
    for command in ("git push --force origin topic", "git push -f origin topic", "git push origin +topic",
                    "git push origin :topic", "git push origin topic:main", "git push https://evil.example x"):
        hub.asks(command)
        hub.orch.loop_detector.reset()
    for pattern in ("git stash *", "npm run refresh"):
        assert hub.ask_rule(pattern).status_code == 200


@helper_program_posix
def test_different_scripts_run_through_a_launcher_do_not_suggest_every_script(hub):
    hub.approve_by_hand("uv run python a.py", "uv run python b.py", "uv run python c.py")
    assert hub.suggested() == {}
    hub.approve_by_hand("uv run pytest a", "uv run pytest b", "uv run pytest c")
    assert list(hub.suggested()) == ["uv run pytest *"]


# ── what is never proposed, however often it was approved ────────────────────


@helper_program_posix
def test_dangerous_classes_are_never_suggested_however_often_they_were_approved(hub):
    often = ["git reset --hard", "rm notes.txt", "git push origin :main", "cargo clean", "git checkout src",
             "make test CC=evil", "npm publish"]
    for command in often * 3:
        hub.orch.loop_detector.reset()                              # this is weeks of a real hub
        task_id = hub.asks(command)
        hub.client.post(f"/autonomy/tasks/{task_id}/decision", headers=OWNER, json={"action": "accept"})
        hub.tick(task_id)
    ran = {tuple(words) for words in hub.ran()}
    assert {("cargo", "clean"), ("rm", "notes.txt"), ("git", "checkout", "src")} <= ran     # they did run
    offered = hub.suggested()
    # What is left is the exact text of one command, which a * would never stand for.
    assert set(offered) == {"make test CC=evil"}, offered


@helper_program_posix
def test_one_no_from_the_owner_keeps_the_whole_class_from_being_suggested(hub):
    hub.approve_by_hand("cargo test a", "cargo test b", "cargo test c")
    assert "cargo test *" in hub.suggested()
    hub.decide(hub.asks("cargo test nightly"), "reject")
    assert hub.suggested() == {}


@helper_program_posix
def test_only_approvals_the_signed_audit_log_records_count(hub, monkeypatch):
    hub.approve_by_hand("cargo test a", "cargo test b", "cargo test c")
    log = hub.orch.intent_log
    kept = list(log._entries)
    try:
        # A row written into the queue alone is no approval: its entry is not in the log.
        last = hub.queue.list(kind="toolrpc.terminal_run", limit=1)[0]
        monkeypatch.setattr(log, "list", lambda limit=100: [
            entry for entry in reversed(kept) if entry["metadata"].get("task_id") != last.id])
        assert hub.suggested() == {}
        monkeypatch.undo()
        # A log somebody edited proves nothing at all.
        broken = dict(kept[-1], why="edited")
        log._entries = [*kept[:-1], broken]
        found = hub.state()["suggestions"]
        assert found == {"items": [], "audited": False}
        code, _out, err = hub.nerva("approvals", "suggest")
        assert code != 0 and "does not verify" in err
    finally:
        log._entries = kept
    assert "cargo test *" in hub.suggested()


# ── what a rule covers, and what still asks beside it ────────────────────────


@helper_program_posix
def test_a_rule_covers_its_class_and_nothing_beside_it(hub):
    hub.allow("cargo *")
    (hub.root / "leak").symlink_to("/etc")
    try:
        assert hub.run("cargo bench -- '^a(b|c)$'")["ok"] is True   # a quoted operator is one word
        assert hub.ran()[-1] == ["cargo", "bench", "--", "^a(b|c)$"]
        for command in (
                "cargo bench ; rm x", "cargo bench && ls", "cargo bench | tee x", "cargo bench > x",
                "cargo bench $(id)", 'cargo bench "$HOME"', "cargo bench `id`", "cargo bench\nrm x",
                "cargo bench --config x", "cargo bench -c x", "cargo clean", "cargo install evil", "cargo publish",
                "cargo run evil", "cargo bench ../up", "cargo bench /etc/passwd", "cargo bench .env",
                "cargo bench leak/passwd", "cargo bench CC=evil", "cargo bench https://evil.example",
                "cargo bench host:path", "cargo bench @args", "cargo bench '~/x'",
                "FOO=1 cargo bench", "./cargo bench", "sudo cargo bench", "sh -c 'cargo bench'", "npm bench"):
            answer = hub.run(command)
            assert answer["ok"] is False and answer["reason"] != "execution_failed", (command, answer)
            hub.orch.loop_detector.reset()
        assert hub.ran() == [["cargo", "bench", "--", "^a(b|c)$"]]
        hub.asks("cargo bench", cwd=hub.root / "sub")               # another folder
        hub.asks("cargo bench", agent="ultron")                     # another agent
        assert hub.run("cargo bench", cwd=hub.root)["ok"] is True   # the same folder, written out
    finally:
        (hub.root / "leak").unlink()


@pytest.mark.parametrize("pattern,reason", [
    ("sh -c 'rm -rf /'", "program_never"), ("bash *", "program_never"), ("BASH.exe x", "program_never"),
    ("sudo make", "program_never"), ("xargs ls", "program_never"), ("systemctl status", "program_never"),
    ("mkfs.ext4 x", "program_never"), ("rm *", "program_never"), ("curl *", "program_never"),
    ("vim.tiny x", "program_never"), ("sqlite3 x.db", "program_never"), ("ssh host", "program_never"),
    ("uv run bash x", "program_never"), ("uv run --with a --with b bash x", "program_never"),
    ("uv run /usr/bin/env x", "program_never"), ("taskset 1 bash x", "program_never"), ("hyperfine *", "program_never"),
    ("uv run python -m agents.cli approvals accept 1", "program_never"), ("python ./agents/cli/nerva.py x", "program_never"),
    ("python cli/nerva.py x", "program_never"), ("nerva approvals accept 1", "program_never"),
    ("mksh x", "program_never"), ("python -m agents.cli approvals accept 1", "program_never"), ("docker run -v /:/x box", "program_never"), ("python -m timeit x", "program_never"),
    ("git -c alias.x='!id' x", "option_never"), ("python -c 'x'", "option_never"), ("node --eval 1", "option_never"),
    ("python3.12 -Bc x", "option_never"), ("ruby -rsocket x", "option_never"), ("git push --forc", "option_never"),
    ("git -C /x status", "option_never"), ("find . -exec ls", "option_never"), ("tar -xf a --to-command=x", "option_never"),
    ("uv run python -Bc 'x'", "option_never"), ("npx node -p 'x'", "option_never"),
    ("tar cIf 'sh x' a b", "option_never"), ("tar -I 'sh x' -cf a b", "option_never"),
    ("uv run python *", "star_too_wide"), ("npx tsx *", "star_too_wide"), ("uv run --with a python *", "star_too_wide"),
    ("uv run --with a *", "star_too_wide"), ("tar *", "star_too_wide"), ("cargo r *", "star_too_wide"),
    ("git clean *", "word_never"), ("npm publish", "word_never"), ("git push origin :main", "word_never"),
    ("git config alias.x y", "word_never"), ("npm run clean:all", "word_never"),
    ("git *", "star_too_wide"), ("python *", "star_too_wide"), ("npm run *", "star_too_wide"),
    ("pip install *", "star_too_wide"), ("npx *", "star_too_wide"), ("make *", "star_too_wide"),
    ("cargo * test", "star_place"), ("carg*", "star_place"), ("*", "star_place"),
    ("cargo test; ls", "pattern_shape"), ("cargo test && ls *", "pattern_shape"), ("/usr/bin/cargo test", "pattern_shape"),
    ("cargo test 'x", "pattern_shape"), ("", "pattern_shape"), ("A=1 cargo", "pattern_shape"),
    ("cargo test " + "x" * 200, "too_long"), ("cargo tést", "pattern_shape"),
])
def test_the_owner_is_told_why_a_pattern_cannot_be_a_rule_and_no_card_is_filed(hub, pattern, reason):
    asked = hub.ask_rule(pattern)
    assert (asked.status_code, asked.json()["reason"]) == (409, reason), asked.text
    assert asked.json()["message"] and hub.state()["waiting"] == []


@helper_program_posix
def test_the_owners_own_deny_pattern_beats_a_rule(hub, monkeypatch):
    hub.allow("cargo test *")
    monkeypatch.setenv("JARVIS_SMART_APPROVAL_DENY", '["cargo test secret*"]')
    assert hub.run("cargo test open")["ok"] is True
    hub.asks("cargo test secret-suite")
    monkeypatch.setenv("JARVIS_SMART_APPROVAL_DENY", '["cargo*"]')
    assert hub.ask_rule("cargo doc").json()["reason"] == "flagged"


# ── who and when ─────────────────────────────────────────────────────────────


@helper_program_posix
def test_only_a_clean_turn_of_the_owners_own_uses_a_rule(hub, monkeypatch):
    from agents.core import session_runtime, subagents
    from agents.core.learning import memory_proposals

    hub.allow("cargo test *")
    hub.asks("cargo test a", who=Principal(channel="telegram", admin=True, sender="1", chat="1"))
    hub.asks("cargo test a", origin="web")                          # the turn read text from outside
    with monkeypatch.context() as patch:
        patch.setattr(session_runtime, "turn_is_the_hubs_own", lambda: True)
        hub.asks("cargo test a")                                    # a loop, a recurring instruction
    with monkeypatch.context() as patch:
        patch.setattr(subagents, "current_delegation", lambda: {
            "spawn_id": "s", "parent": "jarvis", "turn": "t", "goal": "g"})
        hub.asks("cargo test a")
    with monkeypatch.context() as patch:
        patch.setattr(hub.orch, "session_trust", lambda _sid: memory_proposals.TRUST_UNCLEAN)
        hub.asks("cargo test a")
    task_id = hub.worker.govern_enqueue(                            # a scheduled script: no turn at all
        "jarvis", "toolrpc.terminal_run", "scheduled", autonomy_level="ask", risk_tier=3,
        payload={"tool": "terminal_run", "target": "terminal_run",
                 "args": {"target": "local-host", "command": "cargo test a"}})
    assert hub.queue.get(task_id).status == "blocked"
    assert hub.ran() == []
    assert hub.run("cargo test a")["ok"] is True


@pytest.mark.parametrize("mode", ["ask", "off"])
@helper_program_posix
def test_a_stricter_approval_mode_holds_a_command_already_let_through(hub, mode):
    hub.allow("cargo test *")
    task_id = hub.propose("cargo test a")
    assert hub.queue.get(task_id).status == "approved"
    hub.worker.policy.mode = mode
    hub.tick(task_id)
    assert hub.queue.get(task_id).status == "blocked" and hub.ran() == []
    assert hub.state()["rules"][0]["paused"] == "the approval mode is not auto"
    hub.asks("cargo test a")


@helper_program_posix
def test_a_revoked_rule_stops_a_command_on_its_way_also_at_the_handlers_door(hub, monkeypatch):
    rule = hub.allow("cargo test *")
    task_id = hub.propose("cargo test a")
    hub.ledger.revoke(rule["id"])
    hub.tick(task_id)
    task = hub.queue.get(task_id)
    assert (task.status, task.decided_by, task.decision) == ("blocked", "policy", "needs-approval")

    rule = hub.allow("cargo test *")
    task_id = hub.propose("cargo test b")
    check = hub.worker._recalled_from_command_rule

    def revoked_in_between(task):
        recalled = check(task)
        hub.ledger.revoke(rule["id"])
        return recalled

    monkeypatch.setattr(hub.worker, "_recalled_from_command_rule", revoked_in_between)
    hub.tick(task_id)
    assert hub.ran() == []
    assert hub.queue.get(task_id).result["status"] != "ok"


@helper_program_posix
def test_a_rule_pauses_when_its_target_leads_somewhere_else(hub, monkeypatch):
    hub.allow("cargo test *")
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_ROOTS", f"{hub.root},{hub.root.parent / 'bin'}")
    hub.asks("cargo test a")
    assert hub.state()["rules"][0]["paused"] == "the target changed since you approved it"


@helper_program_posix
def test_at_most_eight_a_minute_run_without_asking(hub):
    hub.allow("cargo test *")
    for number in range(CHAT_EDITS_PER_MINUTE):
        hub.orch.loop_detector.reset()
        assert hub.run(f"cargo test n{number}")["ok"] is True
    hub.orch.loop_detector.reset()
    hub.asks("cargo test ninth")


@helper_program_posix
def test_a_rule_survives_a_restart_and_a_changed_row_is_no_rule(hub, tmp_path):
    rule = hub.allow("cargo test *")
    again = PermissionLedger(hub.ledger.path)
    try:
        assert [grant.id for grant in again.command_rules()] == [rule["id"]]
        with again._lock:
            terms = again._conn.execute("SELECT terms FROM grants WHERE id=?", (rule["id"],)).fetchone()[0]
            again._conn.execute("UPDATE grants SET terms=? WHERE id=?",
                                (terms.replace("cargo test *", "cargo *"), rule["id"]))
            again._conn.commit()
    finally:
        again.close()
    assert hub.ledger.command_rules() == []
    hub.asks("cargo test a")


@helper_program_posix
def test_the_same_rule_is_asked_for_once_and_an_edited_card_grants_nothing_wider(hub):
    task_id = hub.ask_rule("cargo test *").json()["task_id"]
    assert hub.ask_rule("cargo test *").json()["reason"] == "already_waiting"
    payload = hub.queue.get(task_id).payload
    wider = {**payload, "terms": {**payload["terms"], "pattern": "cargo *"}}
    hub.client.post(f"/autonomy/tasks/{task_id}/decision", headers=OWNER, json={"action": "edit", "payload": wider})
    hub.tick(task_id)
    assert hub.state()["rules"] == []
    hub.allow("npm run lint")
    assert hub.ask_rule("npm run lint").json()["reason"] == "already_active"


# ── the doors ────────────────────────────────────────────────────────────────


@helper_program_posix
def test_a_guest_neither_reads_nor_asks_and_sees_no_command_in_the_ledger(hub):
    hub.client.app.dependency_overrides.clear()    # the suite takes the user guard away; here it is the point
    hub.allow("cargo test *")
    assert hub.run("cargo test private-name")["ok"] is True
    assert hub.client.get(RULES, headers=USER).status_code in (401, 403)
    assert hub.client.post(RULES, headers=USER, json={"pattern": "cargo doc"}).status_code in (401, 403)
    seen = hub.client.get("/api/permissions", headers=USER)
    assert seen.status_code == 200 and COMMAND_RULE in seen.text
    assert "private-name" not in seen.text and str(hub.root) not in seen.text
    owner = hub.client.get("/api/permissions", headers=OWNER)
    assert "cargo test *" in owner.text


@helper_program_posix
def test_the_command_line_shows_allows_and_ends_rules(hub):
    assert hub.nerva("approvals", "suggest")[1].startswith("no command rule is suggested")
    assert hub.nerva("approvals", "suggest", "--apply", "1")[0] == 2
    assert "every terminal command asks" in hub.nerva("approvals", "rules")[1]
    code, out, _err = hub.nerva("approvals", "allow", "cargo test *", "--folder", str(hub.root / "sub"))
    assert code == 0 and str(hub.root / "sub") in out
    code, _out, err = hub.nerva("approvals", "allow", "bash *")
    assert code != 0 and "It always asks." in err
    card = hub.state()["waiting"][0]
    assert "not in force" in hub.nerva("approvals", "rules")[1]
    hub.decide(card["task_id"])
    rule = hub.state()["rules"][0]
    assert f"{rule['id'][:8]}  cargo test *" in hub.nerva("approvals", "rules")[1]
    assert hub.run("cargo test a", cwd=hub.root / "sub")["ok"] is True
    code, out, _err = hub.nerva("approvals", "revoke", rule["id"][:8])
    assert code == 0 and "asks again" in out
    hub.asks("cargo test a", cwd=hub.root / "sub")


@helper_program_posix
def test_a_real_chat_runs_a_covered_command_twice_and_an_uncovered_one_asks(hub):
    """Through /chat: the first answer the chat read does not stop the second command."""
    hub.allow("cargo test *")

    def says(command):
        hub.model.script[:] = [{"tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": "terminal_run", "arguments": json.dumps({"target": "local-host", "command": command})}}]}]
        answer = hub.client.post("/chat", headers=OWNER, json={"message": "test it", "session_id": "chat-a"})
        assert answer.status_code == 200 and hub.model.script == [], answer.text
        return hub.queue.list(kind="toolrpc.terminal_run", limit=1)[0]

    for name in ("first", "second"):
        assert says(f"cargo test {name}").decision == "command-rule"
    assert hub.ran() == [["cargo", "test", "first"], ["cargo", "test", "second"]]
    assert says("cargo doc").status == "blocked"


def test_a_pattern_reads_back_as_it_was_written():
    for text in ("cargo test *", "npm run lint", "pytest -x *", "cargo bench -- '^a(b|c)$'", "python -m pytest *",
                 "uv run pytest *", "uv run --with a pytest *", "uv run python a.py *", "tar xf *", "git push *"):
        assert str(parse_pattern(text)) == text == str(parse_pattern(shlex.join(shlex.split(text[:-2])) + " *"
                                                                     if text.endswith(" *") else text))
    with pytest.raises(CommandRuleRefused):
        parse_pattern(None)


def test_a_rule_the_action_kernel_denies_names_the_stop_and_the_way_out(hub):
    hub.orch.kill_switch.engage("global", reason="test")
    try:
        refused = hub.ask_rule("cargo test")
    finally:
        hub.orch.kill_switch.disengage("global")
    said = refused.json()
    assert (refused.status_code, said["reason"]) == (409, "refused") and hub.state()["waiting"] == []
    assert "kill-switch engaged" in said["message"] and "Trust, Emergency stop" in said["message"]
