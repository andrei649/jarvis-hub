"""H138, H185: the owner opens a terminal in the browser; every line in it is approved, and it is still there
after the page was closed.

One booted hub serves the file. The page is a WebSocket of the real app, the owner's yes is the ordinary
decision route, and what runs are real programs.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agents.core import checkpoint, estop, settings_db
from agents.core.environments import terminal_sessions, windows_console
from agents.core.routers import terminal
from tests.test_h302_process_tree import alive, until

OWNER, USER = {"X-Admin-Token": "h138-owner"}, {"X-User-Token": "h138-user"}
KEY = "sk-ant-" + "Zq9Walker7" * 4
#: Says what it is told: ``size`` prints the size of its terminal each time that changes, ``ask`` reads lines.
PROGRAM = '''
import os, signal, sys, time
words = sys.argv[1:]
def say(text, end="\\n"):
    print(text, end=end, flush=True)
last = None
def size(*_):
    global last
    now = tuple(os.get_terminal_size(1))
    if now != last:
        last = now
        say("size %dx%d" % now)
say("pid %d" % os.getpid())
for word in words:
    kind, _, value = word.partition("=")
    if kind == "size":
        size()
        if hasattr(signal, "SIGWINCH"):
            signal.signal(signal.SIGWINCH, size)
    elif kind == "until":
        while not os.path.exists(value):
            time.sleep(0.02)
            if last and not hasattr(signal, "SIGWINCH"):
                size()
    elif kind == "ask":
        say("name? ", end="")
        for line in sys.stdin:
            say("hello " + line.strip())
            say("name? ", end="")
        say("no more")
    elif kind == "measure":
        say("name? ", end="")
        for line in sys.stdin:
            say("got %d" % len(line.strip()))
            say("name? ", end="")
    elif kind == "tty":
        say("tty %s %s %s" % (sys.stdin.isatty(), sys.stdout.isatty(), os.environ.get("TERM")))
    elif kind == "exit":
        sys.exit(int(value))
    elif kind == "part":
        say(value, end="")
    elif kind == "many":
        for n in range(int(value)):
            print("row", n)
    else:
        say(value or kind)
'''
RUN = f"{sys.executable} program.py"


class Page:
    """One browser page on one terminal: a WebSocket, and what it has shown so far."""

    def __init__(self, hub, ident, since=0):
        self.hub, self.text, self.tail, self.state, self.since = hub, "", "", {}, since
        self.frames, self.closed = [], None
        self._socket = hub.client.websocket_connect(f"/api/terminal/sessions/{ident}/ws?since={since}", headers=OWNER)
        self.ws = self._socket.__enter__()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()
        hub.pages.append(self)

    def _read(self):
        while True:
            try:
                frame = self.ws.receive_json()
            except WebSocketDisconnect as gone:
                self.closed = gone
                return
            except Exception:
                return
            self.frames.append(frame)
            if frame["type"] == "output":
                assert frame["from"] == self.since or frame["missed"], (frame, self.since)
                self.text, self.since = self.text + frame["text"], frame["next"]
                self.tail = ""
            elif frame["type"] == "tail":
                self.tail = frame["text"]
            elif frame["type"] == "state":
                self.state = frame

    def send(self, **frame):
        self.ws.send_json(frame)

    def shows(self, text):
        try:
            until(lambda: text in self.plain())
        except AssertionError as late:
            raise AssertionError(f"{late}: {text[:80]!r} is not in the end of the page, {self.plain()[-600:]!r}") from None
        return self.plain()

    def plain(self):
        return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07", "", self.text + self.tail).replace("\r", "")

    def is_now(self, state):
        until(lambda: self.state.get("state") == state)
        return self.state

    def leave(self):
        """Close the page, once."""
        if self in self.hub.pages:
            self.hub.pages.remove(self)
            with contextlib.suppress(Exception):
                self._socket.__exit__(None, None, None)
            self._thread.join(5)


class Hub:
    def __init__(self, client, orch, root):
        self.client, self.orch, self.root = client, orch, root
        self.pages: list[Page] = []

    def open(self, **body):
        answer = self.client.post("/api/terminal/sessions", headers=OWNER, json={"cwd": str(self.root), **body})
        assert answer.status_code == 201, answer.text
        return answer.json()["id"]

    def line(self, ident, line, **body):
        return self.client.post(f"/api/terminal/sessions/{ident}/lines", headers=OWNER, json={"line": line, **body})

    def list(self):
        answer = self.client.get("/api/terminal/sessions", headers=OWNER)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def session(self, ident):
        return next(row for row in self.list()["sessions"] if row["id"] == ident)

    def asked(self, ident, line, **body) -> int:
        answer = self.line(ident, line, **body)
        assert answer.status_code == 202, answer.text
        return answer.json()["line"]["task_id"]

    def decide(self, card, action="accept", *, wait=True):
        answer = self.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": action})
        assert answer.status_code == 200, answer.text
        if action == "accept" and wait:           # as the worker does once a minute, also without a page
            self.client.portal.call(lambda: self.orch.autonomy.tick(limit=5, task_id=card))
            until(lambda: self.orch.autonomy_queue.get(card).status not in ("approved", "running"))
        return self.orch.autonomy_queue.get(card)

    def run(self, ident, line, **body) -> int:
        """Type a line, approve it, and wait until it runs or has ended."""
        card = self.asked(ident, line, **body)
        task = self.decide(card)
        assert task.result["result"]["ok"] is True, task.result
        return card

    def on_the_card(self, card) -> dict:
        preview = self.client.get(f"/api/autonomy/tasks/{card}/preview", headers=OWNER).json()
        return {row["field"]: row["value"] for row in preview["effects"]}

    def close(self, ident, **params):
        return self.client.delete(f"/api/terminal/sessions/{ident}", headers=OWNER, params=params)


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents import web

    before, home = dict(os.environ), tmp_path_factory.mktemp("h138")
    root = (home / "files").resolve()
    (root / "inner").mkdir(parents=True)
    (root / "program.py").write_text(PROGRAM, encoding="utf-8")
    (root / "inner" / "program.py").write_text(PROGRAM, encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"],
            "JARVIS_USER_TOKEN": USER["X-User-Token"], "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "JARVIS_ACTION_KERNEL": "1", "JARVIS_TERMINAL_TARGETS": "1", "JARVIS_TERMINAL_LOCAL_HOST": "1",
            "JARVIS_TERMINAL_LOCAL_ROOTS": str(root), "JARVIS_KEY_DIR": str(home / "keys"),
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        settings_db.init_db(force=True)
        with TestClient(web.app) as client:
            yield Hub(client, web.orch, root)
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture(autouse=True)
def nothing_left(hub):
    yield
    estop.disengage()
    for page in tuple(hub.pages):
        page.leave()
    for row in hub.list()["sessions"]:
        hub.close(row["id"], running="stop")
    assert hub.list()["sessions"] == []
    hub.orch.loop_detector.reset()                       # the many lines of this file are not one minute of a person
    terminal_sessions.of(hub.orch)._asked_at.clear()


@pytest.fixture
def signed_out(monkeypatch):
    """Call it, and the owner's credential of the open pages holds no more."""
    from agents import web

    real, ended = web._admin_credential_ok, []
    monkeypatch.setattr(web, "_admin_credential_ok", lambda supplied: not ended and real(supplied))
    yield lambda: ended.append(True)
    ended.clear()


# ── a line, its card, its output ─────────────────────────────────────────────

def test_a_governed_terminal_streams_resizes_and_is_found_again(hub):
    """The acceptance, whole: nothing runs before the yes, output comes while the program runs, it learns the
    new size, and a page that comes back gets exactly what it missed."""
    go = hub.root / "go-1"
    ident = hub.open(cols=100, rows=30)
    page = Page(hub, ident)
    card = hub.asked(ident, f"{RUN} size one until={go} two")
    waiting = page.is_now("waiting")
    assert waiting["line"]["task_id"] == card and waiting["line"]["command"].endswith("two")
    assert hub.orch.processes.of_task(card) is None and "pid" not in page.plain()       # nothing runs yet

    hub.decide(card, wait=False)                                                        # and then at once
    page.shows("size 100x30")
    page.shows("one")
    assert page.is_now("running")["line"]["process_id"]                                 # and it has not ended
    page.send(type="resize", cols=132, rows=43)
    page.shows("size 132x43")
    pid = int(re.search(r"^pid (\d+)", page.plain(), re.M)[1])

    page.leave()                                                                        # the browser is closed
    assert alive(pid)
    go.touch()
    until(lambda: hub.session(ident)["state"] == "idle")
    again = Page(hub, ident, since=page.since)
    said = again.shows("two")
    assert "one" not in said and "size" not in said and said.count("two") == 1          # only what was missed
    assert "exit code 0" in again.shows("exit code 0")
    fresh = Page(hub, ident)                                                            # a page that knows nothing
    printed = fresh.shows("exit code 0").count("\none")
    assert printed >= 1 if os.name == "nt" else printed == 1          # a Windows console repaints after a resize


def test_a_line_that_is_refused_runs_nothing_and_leaves_the_terminal_usable(hub):
    ident = hub.open()
    page = Page(hub, ident)
    card = hub.asked(ident, f"{RUN} never")
    hub.decide(card, "reject")
    page.is_now("idle")
    page.shows("Nothing ran.")
    assert hub.orch.processes.of_task(card) is None
    hub.run(ident, f"{RUN} exit=3")
    page.shows("exit code 3")


@pytest.mark.parametrize("line, reason", [
    ("rm -rf /", "hardline_denied"), ("echo a | sort", "shell_syntax_unsupported"), ("echo a > b", "shell_syntax_unsupported"),
    ("echo 'a", "command_unparseable"), ("   ", "empty_command"), ("echo " + "a" * 4000, "command_too_long"),
    ("cd ..", "cwd_outside_roots"), ("cd nowhere", "cwd_missing"), ("cd inner extra", "cd_one_folder"),
])
def test_a_line_that_cannot_run_is_refused_with_its_reason_and_files_no_card(hub, line, reason):
    ident = hub.open()
    before = len(hub.orch.autonomy_queue.list(limit=1000))
    answer = hub.line(ident, line)
    assert answer.status_code == 409 and answer.json()["reason"] == reason, answer.text
    assert answer.json()["detail"].endswith((".", "?"))
    assert len(hub.orch.autonomy_queue.list(limit=1000)) == before
    assert hub.session(ident)["state"] == "idle"


def test_only_one_program_runs_in_a_terminal_and_ctrl_c_ends_it(hub):
    ident = hub.open()
    page = Page(hub, ident)
    card = hub.asked(ident, f"{RUN} until=never-1")
    second = hub.line(ident, f"{RUN} two")
    assert (second.status_code, second.json()["reason"]) == (409, "terminal_waiting")
    hub.decide(card)
    page.shows("pid")
    assert hub.line(ident, f"{RUN} two").json()["reason"] == "terminal_busy"
    page.send(type="interrupt")
    page.is_now("idle")
    assert "KeyboardInterrupt" in page.plain() or "signal" in page.plain()


def test_the_emergency_stop_ends_what_runs_in_a_terminal(hub):
    ident = hub.open()
    page = Page(hub, ident)
    hub.run(ident, f"{RUN} until=never-2")
    pid = int(re.search(r"^pid (\d+)", page.shows("pid"), re.M)[1])
    estop.engage("test")
    page.is_now("idle")
    page.shows("the emergency stop ended it")
    until(lambda: not alive(pid))


def test_no_line_is_asked_for_while_the_approval_mode_would_let_none_run(hub, monkeypatch):
    ident = hub.open()
    monkeypatch.setattr(hub.orch.autonomy.policy, "mode", "ask")
    answer = hub.line(ident, f"{RUN} never")
    assert (answer.status_code, answer.json()["reason"]) == (409, "mode_not_auto"), answer.text


def test_an_approved_line_waits_while_the_agents_are_stopped_and_says_so(hub):
    ident = hub.open()
    page = Page(hub, ident)
    card = hub.asked(ident, f"{RUN} now")
    page.is_now("waiting")
    assert hub.client.post("/api/security/kill-switch", headers=OWNER, json={"engage": True}).status_code == 200
    try:
        hub.decide(card, wait=False)
        until(lambda: page.state["line"] and page.state["line"]["approved"])
        assert "pid" not in page.plain()
    finally:
        assert hub.client.post("/api/security/kill-switch", headers=OWNER, json={"engage": False}).status_code == 200
    page.shows("exit code 0")


def test_forget_me_takes_what_the_open_terminals_showed(hub):
    from agents.core import data_purge

    ident = hub.open()
    page = Page(hub, ident)
    hub.run(ident, f"{RUN} about-me")
    page.shows("exit code 0")
    hub.client.portal.call(data_purge.clear_live_memory, hub.orch)
    fresh = Page(hub, ident)
    fresh.is_now("idle")
    assert "about-me" not in fresh.text
    until(lambda: page.closed)


# ── what is typed while it runs ──────────────────────────────────────────────

def test_typing_into_a_program_must_be_asked_for_and_stands_on_the_card(hub):
    ident = hub.open()
    page = Page(hub, ident)
    card = hub.asked(ident, f"{RUN} tty ask")                         # not asked for: it finds nobody at its input
    assert hub.on_the_card(card)["typed input"].startswith("not allowed.")
    hub.decide(card)
    page.shows("xterm-256color")                                      # its own words: the command's line says "tty" too
    if os.name == "nt":
        page.shows("name? ")
        page.send(type="interrupt")                                   # there it waits for what nobody can type
    else:
        page.shows("no more")
    page.is_now("idle")
    # On Windows the console is one piece: the program could read, and the hub lets nothing through.
    assert f"tty {os.name == 'nt'} True xterm-256color" in page.plain()

    card = hub.asked(ident, f"{RUN} tty ask", typed_input=True)
    assert "is not asked about again" in hub.on_the_card(card)["typed input"]
    hub.decide(card)
    page.shows("name? ")                                              # a line without an end is seen at once
    page.shows("tty True True xterm-256color")
    page.send(type="input", text="Ada\n")
    page.shows("hello Ada")
    until(lambda: page.tail.endswith("name? "))                       # the same open line again, which is new
    page.send(type="input", text="\x04")
    page.is_now("idle")


def test_every_place_that_can_say_yes_shows_whether_typing_is_part_of_it(hub):
    """A chat, the command line and an editor show the same card, so none of them hides the free hand."""
    from agents.cli.chat_prompts import render_card
    from agents.core.acp.render import card_tool_call
    from agents.core.approval_commands import request_text
    from agents.core.autonomy import approval_contract

    ident = hub.open()
    card = hub.asked(ident, f"{RUN} ask", typed_input=True)
    row = next(row for row in hub.client.get("/autonomy/approvals", headers=OWNER).json()["pending"] if row["id"] == card)
    line, out = next(c for c in approval_contract.pending(hub.orch) if str(c["ref"]).endswith(str(card))), io.StringIO()
    render_card(SimpleNamespace(err=out), row)
    for shown in (request_text(hub.orch, line)[0], out.getvalue(), json.dumps(card_tool_call(row))):
        assert "is not asked about again" in shown and ident in shown, shown


def test_what_is_typed_when_nobody_allowed_it_is_refused(hub):
    ident = hub.open()
    page = Page(hub, ident)
    page.send(type="input", text="hello\n")
    until(lambda: any(f["type"] == "refused" and f["reason"] == "nothing_runs" for f in page.frames))
    hub.run(ident, f"{RUN} until=never-3")
    page.is_now("running")
    page.send(type="input", text="hello\n")
    until(lambda: any(f["type"] == "refused" and f["reason"] == "typing_not_approved" for f in page.frames))


def edit(hub, card, *, drop=(), **args):
    """Change the request in the Decision Inbox, which sends the whole of it back. It then waits for a yes again."""
    payload = dict(hub.orch.autonomy_queue.get(card).payload)
    payload = {key: value for key, value in payload.items() if key not in drop} | {"args": {**payload["args"], **args}}
    answer = hub.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "edit", "payload": payload})
    assert answer.status_code == 200 and answer.json()["task"]["status"] == "blocked", answer.text


def test_a_request_changed_in_approvals_shows_in_the_terminal_as_it_will_run(hub):
    ident = hub.open()
    page = Page(hub, ident)
    card = hub.asked(ident, f"{RUN} before")
    page.is_now("waiting")
    edit(hub, card, command=f"{RUN} after", background_minutes=7)
    until(lambda: page.state["line"]["command"].endswith("after"))
    assert page.state["line"]["minutes"] == 7
    hub.decide(card)
    page.shows("exit code 0")
    assert "\nafter" in page.plain() and "\nbefore" not in page.plain()


def test_a_request_changed_into_a_shell_that_takes_what_is_typed_does_not_run(hub):
    ident = hub.open()
    page = Page(hub, ident)
    card = hub.asked(ident, f"{RUN} ask", typed_input=True)
    edit(hub, card, command="bash")
    task = hub.decide(card)
    assert "shell_for_typing" in json.dumps(task.result) and hub.orch.processes.of_task(card) is None
    page.is_now("idle")


def test_a_request_changed_into_one_that_no_terminal_runs_does_not_run(hub):
    ident = hub.open()
    page = Page(hub, ident)
    card = hub.asked(ident, f"{RUN} short")
    edit(hub, card, background_minutes=None)
    task = hub.decide(card)
    assert "terminal_changed" in json.dumps(task.result)
    page.is_now("idle")
    assert "\nshort" not in page.shows("Nothing ran.")


def test_a_request_taken_from_its_terminal_leaves_that_free_and_does_not_claim_that_nothing_runs(hub):
    ident = hub.open()
    page = Page(hub, ident)
    card = hub.asked(ident, f"{RUN} elsewhere")
    edit(hub, card, drop=(terminal_sessions.KEY,))
    page.is_now("idle")
    assert "no longer belongs to this terminal" in page.shows("Approvals") and "Nothing ran" not in page.plain()
    hub.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "reject"})


@pytest.mark.parametrize("line", ["bash", "/bin/sh -i", "env bash", "bash --norc", "pwsh -NoLogo", "cmd.exe", "env -u HOME bash",
                                  "sudo -u root bash", "env -C /tmp -u HOME bash", "bash /dev/stdin"])
def test_a_bare_shell_that_takes_what_is_typed_is_refused(hub, line):
    ident = hub.open()
    answer = hub.line(ident, line, typed_input=True)
    assert (answer.status_code, answer.json()["reason"]) == (409, "shell_for_typing"), answer.text


def test_a_key_the_hub_holds_and_a_command_on_the_floor_are_not_typed_into_a_program(hub, monkeypatch):
    ident = hub.open()
    page = Page(hub, ident)
    hub.run(ident, f"{RUN} ask", typed_input=True)
    page.shows("name? ")
    monkeypatch.setattr(hub.orch.credential_boundary, "holds_known_value", lambda text: KEY in text)
    page.send(type="input", text=KEY + "\n")
    until(lambda: any(f["type"] == "refused" and f["reason"] == "raw_credential_refused" for f in page.frames))
    page.send(type="input", text="rm -rf /\n")
    until(lambda: any(f["type"] == "refused" and f["reason"] == "hardline_denied" for f in page.frames))
    assert "hello" not in page.plain()


def test_more_than_a_terminal_takes_at_once_is_refused_whole_and_not_cut(hub):
    """A terminal keeps 4,095 bytes of a line and drops the rest; a letter may take several."""
    ident = hub.open()
    page = Page(hub, ident)
    hub.run(ident, f"{RUN} measure", typed_input=True)
    page.shows("name? ")
    page.send(type="input", text="\u0103" * 3000 + "\n")
    until(lambda: any(f["type"] == "refused" and f["reason"] == "typing_too_long" for f in page.frames))
    longest = "a" * (terminal_sessions.TYPED_CHARS - 1)
    page.send(type="input", text=longest + "\n")
    # The program says how much reached it: a Windows console repaints a line longer than its window.
    page.shows(f"got {len(longest)}")


def test_where_the_computer_gives_no_terminal_the_program_still_streams_and_can_be_typed_into(hub, monkeypatch):
    def none(*_args):
        raise OSError("no terminal")

    monkeypatch.setattr(os, "openpty", none, raising=False)
    monkeypatch.setattr(windows_console, "_kernel", none)
    ident = hub.open()
    page = Page(hub, ident)
    hub.run(ident, f"{RUN} tty ask", typed_input=True)
    page.shows("tty False False")
    page.shows("name? ")
    assert page.is_now("running")["real"] is False
    page.send(type="input", text="Ada\r")
    page.shows("hello Ada")
    page.send(type="interrupt")                                       # no Ctrl+C reaches it, so it is stopped
    page.shows("you stopped it")


# ── what is shown ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("words", [f"SERVICE_TOKEN={KEY}", f"part=SERVICE_TOKEN={KEY[:20]} part={KEY[20:]}",
                                   f"found \x1b[31m{KEY[:9]}\x1b[0m{KEY[9:]}"])
def test_a_key_a_program_prints_is_masked_on_the_page_and_in_the_file(hub, words):
    ident = hub.open()
    page = Page(hub, ident)
    script = hub.root / "says.py"
    script.write_text(f"import sys\nfor w in {[w.removeprefix('part=') for w in words.split(' ')]!r}:\n"
                      "    sys.stdout.write(w)\n    sys.stdout.flush()\nprint()\nprint('after')\n", encoding="utf-8")
    card = hub.run(ident, f"{sys.executable} says.py")
    page.shows("after")
    seen = json.dumps(page.frames) + page.plain() + json.dumps(hub.list())
    kept = hub.orch.processes.log(hub.orch.processes.of_task(card)).read(None, 10_000)["text"]
    assert KEY not in seen and KEY not in re.sub(r"\x1b\[[0-9;]*m", "", kept) and KEY[9:] not in seen


def test_more_output_than_a_terminal_keeps_says_so_and_the_end_is_there(hub, monkeypatch):
    monkeypatch.setattr(terminal_sessions, "KEPT_CHARS", 20_000)
    ident = hub.open()
    hub.run(ident, f"{RUN} many=20000 last")
    until(lambda: hub.session(ident)["state"] == "idle")
    page = Page(hub, ident)
    page.shows("last")
    assert next(f for f in page.frames if f["type"] == "output")["missed"] > 0 and len(page.text) <= 21_000


# ── several tabs, and what is kept (H185) ────────────────────────────────────

def test_two_terminals_keep_their_own_folder_and_output(hub):
    first, second = hub.open(), hub.open()
    assert hub.line(second, "cd inner").json()["cwd"] == str(hub.root / "inner")
    hub.run(first, f"{RUN} from-first until=never-4")
    hub.run(second, f"{RUN} from-second")
    one, two = Page(hub, first), Page(hub, second)
    two.shows("exit code 0")
    one.shows("from-first")
    assert "from-second" not in one.plain() and "from-first" not in two.plain()
    rows = {row["id"]: row for row in hub.list()["sessions"]}
    assert (rows[first]["cwd"], rows[second]["cwd"]) == (str(hub.root), str(hub.root / "inner"))
    assert hub.orch.processes.get(rows[first]["line"]["process_id"])["cwd"] == str(hub.root)
    assert hub.line(second, "cd").json()["cwd"] == str(hub.root) and hub.line(second, "cd -").json()["cwd"] == str(hub.root / "inner")


def test_the_page_that_came_last_holds_the_terminal_and_the_other_is_told(hub):
    ident = hub.open()
    first = Page(hub, ident)
    first.is_now("idle")
    second = Page(hub, ident)
    until(lambda: first.closed)
    assert first.closed.code == 4409
    second.is_now("idle")
    assert second.closed is None


def test_a_page_that_asks_for_something_after_another_took_the_terminal_is_told_too(hub, monkeypatch):
    """Without the reason it would connect again and take the terminal back."""
    monkeypatch.setattr(terminal, "_LOOK_SECONDS", 60)                # so that what the page sends is what finds it out
    ident = hub.open()
    page = Page(hub, ident)
    page.is_now("idle")
    terminal_sessions.of(hub.orch).get(ident).page = object()
    page.send(type="resize", cols=90, rows=30)
    until(lambda: page.closed)
    assert page.closed.code == 4409


def test_closing_asks_what_becomes_of_a_program_that_still_runs(hub):
    ident = hub.open()
    page = Page(hub, ident)
    card = hub.run(ident, f"{RUN} until=never-5")
    record = hub.orch.processes.of_task(card)
    asked = hub.close(ident)
    assert (asked.status_code, asked.json()["reason"]) == (409, "program_running")
    assert hub.close(ident, running="leave").status_code == 200
    until(lambda: page.closed)
    assert page.closed.code == 4404
    assert hub.orch.processes.get(record["id"])["status"] == "running"                  # it is in Background programs
    hub.client.portal.call(lambda: hub.orch.processes.stop(record["id"]))
    other = hub.open()
    card = hub.run(other, f"{RUN} until=never-6")
    assert hub.close(other, running="stop").status_code == 200
    assert hub.orch.processes.of_task(card)["why"] == "owner"


def test_a_yes_that_comes_after_the_terminal_was_closed_runs_nothing(hub, monkeypatch):
    ident = hub.open()
    card = hub.asked(ident, f"{RUN} late")
    assert hub.close(ident).status_code == 200
    assert hub.orch.autonomy_queue.get(card).status == "rejected"                       # its card went with it
    other = hub.open()
    card = hub.asked(other, f"{RUN} late")
    terminal_sessions.of(hub.orch)._sessions.clear()                                    # as after a restart of the hub
    task = hub.decide(card)
    assert "terminal_closed" in json.dumps(task.result) and hub.orch.processes.of_task(card) is None


def test_a_terminal_nobody_looks_at_is_closed_after_half_an_hour_but_not_while_a_program_runs(hub, monkeypatch):
    held, now = terminal_sessions.of(hub.orch), [time.monotonic()]
    monkeypatch.setattr(held, "_clock", lambda: now[0])
    looked_at, idle, busy = hub.open(), hub.open(), hub.open()
    page = Page(hub, looked_at)
    page.is_now("idle")
    hub.run(busy, f"{RUN} until=never-7")
    now[0] += terminal_sessions.IDLE_SECONDS + 1
    assert {row["id"] for row in hub.list()["sessions"]} == {looked_at, busy}
    assert idle not in {row["id"] for row in hub.list()["sessions"]}


def test_somebody_who_types_quickly_is_slowed_down_and_does_not_stop_the_hub(hub):
    ident = hub.open()
    for _ in range(hub.orch.loop_detector.max_repeats):
        hub.decide(hub.asked(ident, f"{RUN} quick"), "reject")
    answer = hub.line(ident, f"{RUN} quick")
    assert (answer.status_code, answer.json()["reason"]) == (409, "too_many_lines")
    assert not hub.orch.loop_detector.tripped


def test_there_is_a_limit_to_how_many_are_open(hub, monkeypatch):
    monkeypatch.setattr(terminal_sessions, "MAX_SESSIONS", 2)
    hub.open()
    hub.open()
    answer = hub.client.post("/api/terminal/sessions", headers=OWNER, json={})
    assert (answer.status_code, answer.json()["reason"]) == (409, "terminal_limit")


# ── who may ──────────────────────────────────────────────────────────────────

def test_a_terminal_is_the_owners_alone(hub):
    ident = hub.open()
    for method, path in (("GET", "/api/terminal/sessions"), ("POST", "/api/terminal/sessions"), ("POST", "/api/terminal/ticket"),
                         ("POST", f"/api/terminal/sessions/{ident}/lines"), ("DELETE", f"/api/terminal/sessions/{ident}")):
        assert hub.client.request(method, path, headers=USER, json={}).status_code in (401, 403), path
    address = f"/api/terminal/sessions/{ident}/ws"
    for headers in (USER, {**OWNER, "Origin": "https://elsewhere.example"}, {"X-Admin-Token": "wrong"}):
        with pytest.raises(WebSocketDisconnect), hub.client.websocket_connect(address, headers=headers):
            pass
    ticket = hub.client.post("/api/terminal/ticket", headers=OWNER).json()
    offered = [ticket["protocol"], f"nerva-ticket.{ticket['ticket']}"]
    with hub.client.websocket_connect(address, subprotocols=offered) as ws:
        assert ws.receive_json()["type"] == "state"
    with pytest.raises(WebSocketDisconnect), hub.client.websocket_connect(address, subprotocols=offered):
        pass                                                                             # a ticket opens once


def test_a_page_whose_sign_in_ends_is_shut_out_also_when_it_asks_for_nothing(hub, signed_out):
    page = Page(hub, hub.open())
    page.is_now("idle")
    signed_out()
    until(lambda: page.closed)
    assert page.closed.code == 1008


def test_what_is_typed_after_the_sign_in_ended_reaches_no_program(hub, signed_out, monkeypatch):
    monkeypatch.setattr(terminal, "_GUARD_SECONDS", 60)               # so that only what the page asks for is judged
    ident = hub.open()
    page = Page(hub, ident)
    hub.run(ident, f"{RUN} ask", typed_input=True)
    page.shows("name? ")
    signed_out()
    page.send(type="input", text="Ada\n")
    until(lambda: page.closed)
    assert page.closed.code == 1008 and "Ada" not in terminal_sessions.of(hub.orch).get(ident).read(0)["text"]


def test_with_the_terminal_switched_off_it_says_what_to_switch_on(hub, monkeypatch):
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "0")
    said = hub.list()
    assert said["available"] is False and "JARVIS_TERMINAL_LOCAL_HOST" in said["why"]
    answer = hub.client.post("/api/terminal/sessions", headers=OWNER, json={})
    assert (answer.status_code, answer.json()["reason"]) == (503, "terminal_unavailable")
