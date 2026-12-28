"""H405: every check of a project is recorded, and one that failed keeps the turn open.

One booted hub serves the file. A chat asks its scripted model, the model calls the hub's own ``terminal_run``,
and the programs (``pytest``, ``make``, ``ruff`` and a script) are small stand-ins that end with the code a test
wrote down. The owner's command rules let them run inside the turn; without a rule the owner accepts the card.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import time

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, estop, settings_db
from agents.core.memory import session_index
from agents.core.security import anchor
from agents.core.verify import config, evidence
from tests.platform_marks import helper_program_posix
from tests.support.trusted_python import NO_TRUSTED_PYTHON, trusted_dir, trusted_python
from tests.test_d05_session_checkouts import Hub as ChatHub
from tests.test_h066_chat_edit_permission import Model

pytestmark = helper_program_posix

OWNER = {"X-Admin-Token": "d05-owner"}
PROGRAMS = ("pytest", "make", "ruff")
HOOK = '''\
import json, pathlib, sys
event = json.load(sys.stdin)
here = pathlib.Path(sys.argv[1])
with here.open("a", encoding="utf-8") as seen:
    seen.write(json.dumps(event) + "\\n")
says = here.with_suffix(".says").read_text(encoding="utf-8")
if says == "crash":
    raise SystemExit(3)
if says:
    print(says)
'''


class Hub(ChatHub):
    """Chats with a scripted model about one project; ``codes`` is what each check will end with, in order."""

    def __init__(self, client, orch, root, model, home):
        super().__init__(client, orch, root, model)
        self.codes, self.home, self.number = home / "codes", home, 0

    def begin(self) -> None:
        self.number += 1
        self.chat = self.new_chat(f"h405-{self.number}")
        self.project = self.root / f"shop-{self.number}"
        self.project.mkdir()
        (self.project / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
        (self.project / "Makefile").write_text("lint:\n\ttrue\n", encoding="utf-8")
        self.allowed: set[str] = set()
        self.exits()

    def exits(self, *codes: int) -> None:
        self.codes.write_text("\n".join(map(str, codes)), encoding="utf-8")

    def edit(self, content="total = 2\n", name="shop.py") -> None:
        self.write(self.chat, self.project / name, content)

    def allow(self, command: str) -> None:
        """The owner's rule that lets *command* run in this project without a card."""
        if command not in self.allowed:
            asked = self.client.post("/api/permissions/command-rules", headers=OWNER,
                                     json={"pattern": command, "folder": str(self.project)})
            assert asked.status_code == 200, asked.text
            self.accept(asked.json()["task_id"])
            self.allowed.add(command)

    def turn(self, *steps: str, say="is it done?") -> dict:
        """One turn. A step that begins with ``$`` is a command, any other one is an answer of the model."""
        for step in steps:
            if step[0] == "$":
                self.allow(step[1:])
        self.orch.loop_detector.reset()
        self.model.requests.clear()
        self.model.script = [
            {"tool_calls": [{"id": f"c{n}", "type": "function", "function": {"name": "terminal_run", "arguments": json.dumps(
                {"target": "local-host", "command": step[1:], "cwd": str(self.project)})}}]} if step[0] == "$"
            else {"content": step} for n, step in enumerate(steps)]
        answer = self.client.post("/chat", headers=OWNER, json={"message": say, "session_id": self.chat})
        assert answer.status_code == 200, answer.text
        return answer.json()

    def notes(self) -> list[str]:
        """What the hub put to the model in this turn when it wanted to end."""
        return max(([m["content"] for m in request["messages"] if m["role"] == "user"
                     and str(m["content"]).startswith("[System: ")] for request in self.model.requests), key=len, default=[])

    def ledger(self) -> list[dict]:
        rows = evidence.recent(str(self.project), limit=50)
        assert evidence.verify_chain(self.orch.intent_log)["ok"] is True
        return rows[::-1]

    def kept(self) -> list[tuple]:
        return [(row["command"], row["scope"], row["status"]) for row in self.ledger()]

    def say(self, text) -> str:
        """A slash command, in a chat of its own: its answer would be other text in the chat of the test."""
        if "commands" not in vars(self):
            self.commands = self.new_chat("h405-commands")
        answer = self.client.post("/chat", headers=OWNER, json={"message": text, "session_id": self.commands})
        assert answer.status_code == 200, answer.text
        return answer.json()["reply"]


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    from agents import web

    before, home = dict(os.environ), tmp_path_factory.mktemp("h405")
    root, tools = (home / "files").resolve(), home / "bin"
    root.mkdir()
    tools.mkdir()
    for name in PROGRAMS:
        script = tools / name
        script.write_text(f"#!{sys.executable}\nimport pathlib, sys\n"
                          f"codes = pathlib.Path({str(home / 'codes')!r})\n"
                          "left = codes.read_text().split()\n"
                          "codes.write_text(' '.join(left[1:]))\n"
                          "code = int(left[0]) if left else 0\n"
                          "print('E   assert total == 3' if code else 'all good')\n"
                          "sys.exit(code)\n", encoding="utf-8")
        script.chmod(0o755)
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(root),
            "JARVIS_FILE_WRITE_ROOTS": "", "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"], "JARVIS_USER_TOKEN": "h405-user",
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "JARVIS_ACTION_KERNEL": "1", "JARVIS_TERMINAL_TARGETS": "1", "JARVIS_TERMINAL_LOCAL_HOST": "1",
            "JARVIS_TERMINAL_LOCAL_ROOTS": str(root), "JARVIS_KEY_DIR": str(home / "keys"),
            "JARVIS_SMART_APPROVAL_DENY": "", "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        patch.setattr(anchor.IntentLog.__init__, "__defaults__", (home / "intent_log.json", None))
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True, "project_dir": str(root)})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        evidence.reset_for_tests()
        with TestClient(web.app) as client:
            yield Hub(client, web.orch, root, model, home)
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture
def hub(booted):
    ledger = booted.orch.permission_ledger
    with ledger._lock:              # a rule lets only so many commands through in a minute
        ledger._conn.execute("DELETE FROM grant_uses")
        ledger._conn.execute("DELETE FROM grants")
        ledger._conn.commit()
    booted.begin()
    yield booted
    estop.disengage()
    config.path().unlink(missing_ok=True)
    booted.client.portal.call(booted.orch.processes.shutdown)


# ── a failed check keeps the turn open ───────────────────────────────────────

def test_a_check_that_fails_keeps_the_turn_open_until_it_passes(hub):
    """As shipped: nobody switched anything on."""
    hub.edit()
    hub.exits(1, 1, 0)
    said = hub.turn("$pytest", "Done, it works.", "$pytest", "It is fine now.", "$pytest", "Repaired: the tests pass.")
    assert said["reply"] == "Repaired: the tests pass."
    first, second = hub.notes()
    for note in (first, second):
        assert "'pytest' exited 1" in note and "E   assert total == 3" in note and "failed" in note
    assert [row["exit_code"] for row in hub.ledger()] == [1, 1, 0]
    assert "verification" not in said["outcome"]


def test_a_check_that_keeps_failing_ends_the_turn_and_the_answer_is_marked(hub):
    hub.edit()
    hub.exits(1, 1, 1, 1)
    said = hub.turn("$pytest", "Done.", "$pytest", "Done now.", "$pytest", "The test for the total still fails.", "never asked")
    assert said["reply"] == "The test for the total still fails." and len(hub.notes()) == 2
    assert said["outcome"]["verification"] == {"status": "failed", "check": "pytest", "exit_code": 1}
    # Told once, it is not brought up again in the next turn, and the turn is still marked.
    again = hub.turn("Seven times eight is 56.", say="what is seven times eight?")
    assert (again["reply"], hub.notes()) == ("Seven times eight is 56.", [])
    assert again["outcome"]["verification"]["status"] == "failed"
    # A repair begins a new round.
    hub.edit("total = 3\n")
    hub.exits(1, 0)
    assert hub.turn("$pytest", "Done.", "$pytest", "Now it passes.")["reply"] == "Now it passes."
    assert len(hub.notes()) == 1


def test_a_check_that_fails_after_the_owners_yes_is_taken_up_by_the_next_turn(hub):
    hub.edit()
    hub.exits(1)
    (card,) = hub.ask(hub.chat, ("terminal_run", {
        "target": "local-host", "command": "pytest tests/test_b.py", "cwd": str(hub.project)}))
    _accept_failing(hub, card)
    said = hub.turn("All finished.", "The test for the total fails: I expected 3.")
    assert said["reply"] == "The test for the total fails: I expected 3."
    assert "'pytest tests/test_b.py' exited 1" in hub.notes()[0]
    assert hub.turn("Good night.")["reply"] == "Good night." and hub.notes() == []


def _accept_failing(hub, card) -> None:
    """Accept a card whose command will end with an error."""
    answer = hub.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "accept"})
    assert answer.status_code == 200, answer.text
    hub.client.portal.call(lambda: hub.orch.autonomy.tick(limit=5, task_id=card))


def test_another_check_that_passes_does_not_close_the_one_that_failed(hub):
    hub.edit()
    hub.exits(1, 0, 0)
    said = hub.turn("$pytest", "$make lint", "Lint passes, done.", "$pytest", "The tests pass too.")
    assert said["reply"] == "The tests pass too." and "'pytest' exited 1" in hub.notes()[0]
    assert "verification" not in said["outcome"]


def test_one_test_that_passes_does_not_close_the_suite_that_failed(hub):
    hub.edit()
    hub.exits(1, 0, 0)
    said = hub.turn("$pytest", "$pytest tests/test_a.py", "That test passes.", "$pytest", "All of them pass.")
    assert said["reply"] == "All of them pass." and "'pytest' exited 1" in hub.notes()[0]


def test_a_chosen_part_of_the_tests_that_passes_does_not_close_the_suite_that_failed(hub):
    hub.edit()
    hub.exits(1, 0, 0)
    said = hub.turn("$pytest", "$pytest -k total", "Those pass.", "$pytest", "All of them pass.")
    assert said["reply"] == "All of them pass." and "'pytest' exited 1" in hub.notes()[0]
    assert [scope for _command, scope, _status in hub.kept()] == ["full", "targeted", "full"]


def test_the_folder_of_a_check_is_the_same_however_it_is_written(hub):
    hub.edit()
    hub.exits(1, 0, 1, 0)
    link = hub.root / f"link-{hub.number}"
    link.symlink_to(hub.project)
    for folder in (f"{hub.project}/", str(link)):
        _checks(hub, "pytest")
        _checks(hub, "pytest", cwd=folder)
        assert evidence.pending(hub.chat) == []
        hub.edit("total = 3\n")


def test_a_repair_that_was_not_checked_is_asked_for_the_check_once(hub):
    hub.edit()
    hub.exits(1)
    assert len(hub.turn("$pytest", "Done.", "It fails.") and hub.notes()) == 1
    hub.edit("total = 3\n")
    said = hub.turn("Repaired, all tests pass.", "I did not run them again.")
    assert said["reply"] == "I did not run them again." and "'pytest' exited 1" in hub.notes()[0]
    assert hub.turn("Good night.")["reply"] == "Good night." and hub.notes() == []


def test_the_owner_can_switch_it_off_and_the_answer_is_still_marked(hub):
    assert hub.say("/verify on-stop off") == "Verify-on-stop is now off."
    hub.edit()
    hub.exits(1)
    said = hub.turn("$pytest", "Done.", "never asked")
    assert (said["reply"], hub.notes()) == ("Done.", [])
    assert said["outcome"]["verification"]["status"] == "failed"


def test_on_also_asks_for_a_check_when_none_ran_and_then_for_the_one_that_failed(hub):
    assert hub.say("/verify on-stop on") == "Verify-on-stop is now on."
    hub.edit()
    hub.exits(1, 0)
    said = hub.turn("Done.", "$pytest", "Checked.", "$pytest", "Repaired.")
    assert said["reply"] == "Repaired."
    asked, failed = hub.notes()
    assert "no fresh passing verification" in asked and "'pytest' exited 1" in failed


def test_a_project_without_a_check_of_its_own_is_asked_for_a_script_and_that_one_is_enough(hub):
    assert hub.say("/verify on-stop on") == "Verify-on-stop is now on."
    (hub.project / "pyproject.toml").write_text("", encoding="utf-8")
    (hub.project / "Makefile").unlink()
    hub.edit()
    assert hub.turn("Done.", "I cannot check it.")["reply"] == "I cannot check it."
    assert "`nerva-verify-<what>`" in hub.notes()[0]
    hub.write(hub.chat, hub.project / "nerva-verify-total.py", "raise SystemExit(0)\n")
    _checks(hub, f"{sys.executable} nerva-verify-total.py")
    said = hub.turn("Done.", "never asked")
    assert (said["reply"], hub.notes()) == ("Done.", []) and said["outcome"]["verification"] == {"status": "adhoc"}


def test_an_edit_without_a_check_is_marked_and_not_held_as_shipped(hub):
    hub.edit()
    said = hub.turn("Done.", "never asked")
    assert (said["reply"], hub.notes()) == ("Done.", [])
    assert said["outcome"]["verification"] == {"status": "unverified"}


def test_a_failed_check_in_a_chat_that_changed_nothing_only_reports(hub):
    hub.exits(1)
    said = hub.turn("$pytest", "One test fails.", "never asked", say="run the tests")
    assert (said["reply"], hub.notes()) == ("One test fails.", []) and "verification" not in said["outcome"]


# ── every check is recorded ──────────────────────────────────────────────────

def _checks(hub, *commands, **more) -> None:
    for command in commands:
        cards = hub.ask(hub.chat, ("terminal_run", {
            "target": "local-host", "command": command, "cwd": str(hub.project), **more}))
        for card in cards:
            _accept_failing(hub, card)


def test_a_check_that_is_not_the_projects_own_is_recorded_and_never_stands_for_the_suite(hub):
    hub.edit()
    script = hub.project / "nerva-verify-total.py"
    hub.write(hub.chat, script, "raise SystemExit(0)\n")
    _checks(hub, "ruff check .", f"{sys.executable} nerva-verify-total.py", f"{sys.executable} --version", "ruff --version")
    assert hub.kept() == [("ruff check .", "adhoc", "passed"),
                          (f"{sys.executable} nerva-verify-total.py", "adhoc", "passed")]
    assert hub.turn("Done.")["outcome"]["verification"]["status"] == "adhoc"
    assert evidence.passed_since_edit(str(hub.project), "pytest") is False
    # Neither the script nor taking it away again is a change to the project.
    _checks(hub, "pytest")
    hub.do(hub.chat, "file_delete", {"path": str(script)})
    assert evidence.status(str(hub.project))["status"] == "passed"
    assert "verification" not in hub.turn("Done.")["outcome"]


def test_a_script_of_its_own_that_fails_keeps_the_turn_open_too(hub):
    hub.edit()
    hub.write(hub.chat, hub.project / "nerva-verify-total.py", "raise SystemExit('total is 2')\n")
    _checks(hub, f"{sys.executable} nerva-verify-total.py")
    said = hub.turn("Done.", "$pytest", "The suite passes.")
    assert said["reply"] == "The suite passes." and "total is 2" in hub.notes()[0]
    assert "verification" not in said["outcome"]


def test_a_check_in_the_background_is_recorded_when_it_ends(hub):
    hub.edit()
    hub.exits(1)
    _checks(hub, "pytest", background_minutes=5)
    until = time.monotonic() + 10
    while not hub.kept() and time.monotonic() < until:
        time.sleep(0.05)
    assert hub.kept() == [("pytest", "full", "failed")]
    assert "assert total == 3" in hub.ledger()[0]["output_tail"]
    assert hub.turn("Done.", "It fails.")["reply"] == "It fails."


def test_a_check_that_could_not_start_is_recorded_and_is_neither_a_pass_nor_a_failure(hub, monkeypatch):
    # A computer may have a yarn of its own (a CI runner does): the check's program must be nowhere.
    monkeypatch.setenv("PATH", os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep)
                                               if d and not shutil.which("yarn", path=d)))
    (hub.project / "package.json").write_text('{"scripts": {"test": "jest"}}', encoding="utf-8")
    (hub.project / "yarn.lock").write_text("", encoding="utf-8")
    (hub.home / "bin" / "yarn").unlink(missing_ok=True)
    hub.edit()
    _checks(hub, "yarn run test")
    (row,) = hub.ledger()
    assert (row["status"], row["scope"], row["output_tail"]) == ("error", "full", "It did not run: executable_not_found")
    said = hub.turn("Done.", "never asked")
    assert (said["reply"], said["outcome"]["verification"]) == ("Done.", {"status": "error", "check": "yarn run test"})
    assert "could not run" in hub.say(f"/verify status {hub.project}")


# ── the owner's own gate ─────────────────────────────────────────────────────

@pytest.fixture
def gate(hub):
    """An approved ``verify.before_stop`` hook; ``gate(text)`` sets what it prints."""
    if trusted_python() is None:
        pytest.skip(NO_TRUSTED_PYTHON)
    folder = trusted_dir(hub.home / f"hook-{hub.number}")
    script, seen = folder / "gate.py", folder / "seen.jsonl"
    script.write_text(HOOK, encoding="utf-8")
    script.chmod(0o644)
    made = []

    def says(text="", guard=False):
        seen.with_suffix(".says").write_text(text, encoding="utf-8")
        if not made:
            asked = hub.client.post("/api/hooks", headers=OWNER, json={
                "event": "verify.before_stop", "argv": [str(trusted_python()), str(script), str(seen)], "guard": guard,
                "name": "house rules"})
            assert asked.status_code == 202, asked.text
            hub.accept(asked.json()["task_id"])
            made.append(asked.json()["hook"]["id"])

    says.seen = lambda: [json.loads(line) for line in seen.read_text(encoding="utf-8").splitlines()] if seen.exists() else []
    yield says
    for ident in made:
        assert hub.client.delete(f"/api/hooks/{ident}", headers=OWNER).status_code == 200


def test_the_owners_program_holds_the_answer_and_each_of_its_runs_is_recorded(hub, gate):
    gate('{"action": "continue", "message": "The change log has no line for this."}')
    hub.edit()
    said = hub.turn("Done.", "Done!", "I could not write the change log.", "never asked")
    assert said["reply"] == "I could not write the change log."
    assert len(hub.notes()) == 2 and "The change log has no line for this." in hub.notes()[0]
    event = gate.seen()[0]
    assert (event["hook_event_name"], event["event"], event["session_id"]) == ("pre_verify", "verify.before_stop", hub.chat)
    assert event["extra"] == {"root": str(hub.project), "status": "unverified", "changed_paths": [str(hub.project / "shop.py")],
                              "changed_count": 1, "attempt": 1}
    assert [(row["kind"], row["scope"], row["status"], row["canonical"]) for row in hub.ledger()] == [
        ("hook", "hook", "failed", "house rules")] * 2
    assert said["outcome"]["verification"] == {"status": "held", "check": "house rules"}
    # It ran for this change; a turn that changes nothing does not run it again.
    hub.turn("Good night.")
    assert len(gate.seen()) == 2


def test_the_owners_program_passing_ends_the_turn_and_verifies_nothing(hub, gate):
    gate("")
    hub.edit()
    said = hub.turn("Done.", "never asked")
    assert (said["reply"], hub.notes()) == ("Done.", [])
    assert [(row["scope"], row["status"]) for row in hub.ledger()] == [("hook", "passed")]
    assert said["outcome"]["verification"]["status"] == "unverified"


@pytest.mark.parametrize("guard", [False, True])
def test_a_program_that_crashes_holds_the_answer_only_as_a_guard(hub, gate, guard):
    gate("crash", guard=guard)
    hub.edit()
    said = hub.turn("Done.", "Your program fails.", "It still fails.")
    assert said["reply"] == ("It still fails." if guard else "Done.")
    assert {row["status"] for row in hub.ledger()} == {"error"}


def test_nothing_is_held_under_the_emergency_stop_or_in_plan_mode(hub, gate):
    from agents.core.kernel import plan_mode

    gate('{"action": "block", "message": "no"}')
    hub.edit()
    hub.exits(1)
    _checks(hub, "pytest")
    plan_mode.default_store().enter(hub.chat, owner=True, by="t")
    try:
        assert hub.turn("Planned.")["reply"] == "Planned."
    finally:
        plan_mode.default_store().exit(hub.chat, owner=True, by="t")
    estop.engage(reason="t")
    hub.turn("Stopped.")
    assert hub.notes() == [] and gate.seen() == []


# ── what was there before ────────────────────────────────────────────────────

def test_a_ledger_of_an_earlier_version_keeps_its_rows_and_its_chain(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(tmp_path))
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    evidence.set_db_path(tmp_path / "old" / "evidence.db")
    try:
        evidence.note_task(1, "s")
        evidence.mark_edited(1, tmp_path / "a.py")
        evidence.record_terminal(2, {"command": "pytest", "cwd": str(tmp_path)}, {"exit_code": 1})
        conn = sqlite3.connect(evidence.db_path())
        conn.execute("DROP TABLE gates")
        conn.commit()
        conn.close()
        assert evidence.pending("s")[0]["root"] == str(tmp_path)
        assert evidence.verify_chain()["ok"] is True
    finally:
        evidence.set_db_path(None)


@pytest.mark.parametrize("command, found", [
    ("npx vitest run", "test"), ("uv run mypy src", "typecheck"), ("python3 -m unittest", "test"), ("tsc --noEmit", "typecheck"),
    ("cargo clippy", "lint"), ("go vet ./...", "lint"), (".venv/bin/ruff check .", "lint"), ("npm run test:unit", "test"),
    ("node --test", "test"), ("./gradlew check", "check"), ("bash -e ./hermes-verify-x.sh", "check"), ("./nerva-verify-x.sh", "check"),
    ("CI=1 timeout 60 python nerva-verify-x.py --fast", "check"), ("uv run nerva-verify-x.py", "check"), ("ruff format --check", "format"),
    ("python -X dev -W error nerva-verify-x.py", "check"), ("node --import tsx nerva-verify-x.ts", "check"), ("bun run nerva-verify-x.ts", "check"),
    ("node --experimental-strip-types nerva-verify-x.ts", "check"), ("deno run -A nerva-verify-x.ts", "check"),
    ("go run nerva-verify-x.go", "check"), ("bash -euo pipefail nerva-verify-x.sh", "check"),
    ("powershell -ExecutionPolicy Bypass -File nerva-verify-x.ps1", "check"),
    # not a check: it reads, removes, only parses or only names one, or changes the files
    ("rm nerva-verify-x.py", None), ("cat nerva-verify-x.py", None), ("bash -n nerva-verify-x.sh", None),
    ("python -m py_compile nerva-verify-x.py", None), ("node --check nerva-verify-x.js", None), ("bash -en nerva-verify-x.sh", None),
    ("python make.py nerva-verify-x.py", None), ("deno fmt nerva-verify-x.ts", None), ("python make.py pytest", None), ("git test", None), ("ruff format", None),
    ("npm run dev", None), ("npm install jest", None), ("cargo run", None), ("pytest --version", None), ("echo pytest", None),
    ("go", None), ("npx", None), ("python -c pytest", None), ("", None), ("'", None),
])
def test_which_commands_are_checks_beside_the_projects_own(command, found):
    match = evidence.classify_other(command)
    assert (match[1] if match else None) == found


@pytest.mark.parametrize("command, scope", [
    ("pytest -n 4 --tb short", "full"), ("pytest -q -x .", "full"), ("make test -k", "full"), ("npm test -- --run", "full"),
    ("go test -mod=mod ./...", None), ("go test ./... -v", "full"),
    ("pytest -k total", "targeted"), ("python -m pytest -q -ktotal", "targeted"), ("pytest -m 'not slow'", "targeted"),
    ("pytest --ignore=tests/test_b.py", "targeted"), ("pytest --lf", "targeted"), ("pytest shop", "targeted"), ("pytest -q shop", "targeted"),
    ("npm test -- -t total", "targeted"), ("npm run test -- --testNamePattern=x", "targeted"), ("npm test -- total", "targeted"),
    ("go test ./... -run TestX", "targeted"), ("cargo test total", "targeted"),
])
def test_a_run_of_a_part_of_the_tests_is_not_the_suite(command, scope):
    match = evidence.classify(command, ["pytest", "make test", "npm run test", "go test ./...", "cargo test"])
    assert (match[2] if match else None) == scope


def test_a_part_that_the_owner_named_as_the_projects_check_is_that_check_as_a_whole():
    assert evidence.classify("pytest -m unit", ["pytest", "pytest -m unit"]) == ("pytest -m unit", "test", "full")
