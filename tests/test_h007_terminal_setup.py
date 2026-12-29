"""H007 — the whole first run in a terminal: model, Telegram, tools, a first task and a check.

One real hub (``serve.py`` in its own process) on an empty folder, with a stand-in Ollama and
Telegram on loopback. The walk is ``python scripts/nerva.py setup`` in a process of its own on a
pseudo-terminal without a display, which is what a person has over SSH; everything typed is an
answer to a prompt that was read first, and what was set is read back from the hub.
"""
import io
import json
import os
import re
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from agents.cli import hub_cmd, nerva, setup_cmd
from agents.cli.client import HubError
from tests.platform_marks import pseudo_terminal_posix
from tests.support.rehearsal_hub import free_port
from tests.support.selection_world import OWNER, REPO, Hub, Wire

pytestmark = pytest.mark.timeout(240)

EMPTY = {"TELEGRAM_BOT_TOKEN": None, "TELEGRAM_ALLOWED_USER_IDS": None, "AUTONOMY_OWNER_CHAT_ID": None}
BOT_KEY = "7001:" + ("SyntheticBotValue_" * 2)[:35]       # 35 characters, as Telegram makes them
CLOUD_KEY = "synthetic-provider-value-0001"
MODEL = "pocket:1b"
SCREEN = "/api/onboarding/command-center"


class Terminal:
    """``nerva`` on a pseudo-terminal: read up to a prompt, then answer it."""

    def __init__(self, hub, *args):
        import pty

        ours, theirs = pty.openpty()
        env = {"PATH": os.environ["PATH"], "HOME": str(hub.home), "TERM": "xterm", "SSH_TTY": "/dev/pts/9",
               "PYTHONUTF8": "1", "PYTHON_DOTENV_DISABLED": "1", "JARVIS_HOME": str(hub.home), "JARVIS_TESTING": "1",
               "JARVIS_ADMIN_TOKEN": hub.TOKEN, "NERVA_HUB_URL": f"http://127.0.0.1:{hub.port}"}
        self.fd, self.text, self.at = ours, "", 0
        self.process = subprocess.Popen([sys.executable, str(REPO / "scripts" / "nerva.py"), *args], cwd=REPO, env=env,
                                        stdin=theirs, stdout=theirs, stderr=theirs, start_new_session=True)
        os.close(theirs)

    def until(self, prompt: str, seconds: float = 60.0) -> str:
        """What stands before the next *prompt*."""
        import select

        limit = time.monotonic() + seconds
        while prompt not in self.text[self.at:]:
            assert time.monotonic() < limit, f"no {prompt!r} after:\n{self.text[self.at:]}"
            if select.select([self.fd], [], [], 0.2)[0]:
                try:
                    self.text += os.read(self.fd, 65536).decode("utf-8", "replace").replace("\r\n", "\n")
                except OSError:                                  # Linux: the program has left the terminal
                    assert prompt in self.text[self.at:], f"ended without {prompt!r}:\n{self.text[self.at:]}"
        start, self.at = self.at, self.text.index(prompt, self.at) + len(prompt)
        return self.text[start:self.at]

    def answer(self, prompt: str, text: str) -> str:
        said = self.until(prompt)
        os.write(self.fd, (text + "\n").encode())
        return said

    def end(self) -> int:
        code = self.process.wait(60)
        os.close(self.fd)
        return code


def cli(hub, *args, answers=None, secrets=(), token=None, address=None):
    """The same command in this process. *answers* None is a pipe, not a terminal."""
    out, err, hidden = io.StringIO(), io.StringIO(), iter(secrets)

    def reader(prompt):
        err.write(prompt)
        try:
            return next(hidden)
        except StopIteration:
            raise EOFError from None

    code = nerva.main(list(args), context=nerva.Context(
        environ={"JARVIS_HOME": str(hub.home), "JARVIS_ADMIN_TOKEN": token or hub.TOKEN,
                 **(address or {"NERVA_HUB_URL": f"http://127.0.0.1:{hub.port}"})},
        inp=answers if isinstance(answers, io.StringIO) else io.StringIO(answers or ""), out=out, err=err, secret_reader=None if answers is None else reader))
    return SimpleNamespace(code=code, out=out.getvalue(), err=err.getvalue(), all=out.getvalue() + err.getvalue())


def state(hub):
    """Everything setup can change, as the hub has it."""
    telegram = next(row for row in hub.get("/api/admin/channels/config")["channels"] if row["id"] == "telegram")
    screen = hub.get(SCREEN)
    return {"model": screen["model"]["selected_model"], "steps": screen["wizard"]["completed"],
            "telegram": {field["name"]: field["set"] for field in telegram["fields"]},
            "plugins": {row["id"]: row["enabled"] for row in hub.get("/plugins")["plugins"]},
            "posture": hub.get("/api/onboarding/wizard")["product_posture"]["name"],
            "mode": hub.get("/autonomy/mode")["mode"],
            "keys": [row["id"] for row in hub.get("/api/admin/integrations")["integrations"] if row["key"]["set"]]}


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    home = tmp_path_factory.mktemp("terminal") / "home"
    home.mkdir(mode=0o700)
    wire = Wire()
    try:
        running = Hub(home, wire, {**EMPTY, "SEARXNG_URL": wire.url})     # a search service without a key
        try:
            yield running
        finally:
            running.stop()
    finally:
        wire.shutdown()
        wire.server_close()


def number_of(text, name):
    return re.search(rf"^\s*(\d+)\. {re.escape(name)}", text, re.M).group(1)


@pytest.fixture(scope="module")
def empty(hub):
    """What the command said while the hub had nothing, and what the hub held after each."""
    seen = SimpleNamespace(before=state(hub))
    seen.piped = cli(hub, "setup")
    seen.ended = cli(hub, "setup", "model", answers="")
    seen.stranger = cli(hub, "setup", answers="1\n" * 9, token="somebody-else")
    seen.untouched = state(hub)
    seen.table, seen.check = cli(hub, "setup", "check", "--json"), cli(hub, "setup", "check")
    rows = [row["name"] for row in hub.get("/api/admin/integrations")["integrations"] if row["kind"] == "model"]
    seen.key = cli(hub, "setup", "model", answers=f"k\n{rows.index('openrouter') + 1}\n\n\n", secrets=[CLOUD_KEY])
    seen.after_key = state(hub)

    class Broken(io.StringIO):
        """The model is deleted while the person reads what the first task is."""

        def readline(self, *args):
            line = super().readline(*args)
            if line == "y\n":
                hub.wire.installed.clear()
            return line

    hub.wire.install("gone:1b")
    seen.broken = cli(hub, "setup", "model", answers=Broken("1\ny\n"))
    seen.after_broken = state(hub)
    return seen


@pytest.fixture(scope="module")
def walked(hub, empty):
    """The walk itself. ``heard`` is what stood on the screen before each prompt."""
    screen, heard = Terminal(hub, "setup"), {}
    try:
        heard["model"] = screen.answer("Which one? (Enter leaves it as it is) ", "d")
        screen.answer("goes back) ", MODEL)
        heard["card"] = screen.until("Download it? [y/N] ")
        heard["pulled_unasked"] = list(hub.wire.pulls)
        os.write(screen.fd, b"y\n")
        heard["here"] = screen.until("Which one? (Enter leaves it as it is) ")
        os.write(screen.fd, (number_of(heard["here"], MODEL) + "\n").encode())
        screen.answer("Connect a bot now? [y/N] ", "y")
        screen.answer("Bot token: ", BOT_KEY[:-9])           # not copied whole
        screen.answer("Proxy for Telegram", "")
        screen.answer("Your numeric Telegram user id", str(OWNER))
        heard["mistyped"] = screen.answer("Try again? [y/N] ", "y")
        screen.answer("Bot token: ", BOT_KEY)
        screen.answer("Proxy for Telegram", "")
        screen.answer("Your numeric Telegram user id", str(OWNER))
        heard["tools"] = screen.until("(Enter goes on) ")
        os.write(screen.fd, (number_of(heard["tools"], "News (BBC RSS)") + "\n").encode())
        heard["switched"] = screen.answer("(Enter goes on) ", "")
        screen.answer("Which one? (Enter leaves it as it is) ", "2")
        heard["receipt"] = screen.answer("Which one? (Enter leaves it as it is) ", "2")
        screen.answer("Send it? [Y/n] ", "")
        heard["table"] = screen.until("nerva setup changes any of this.")
        code = screen.end()
    finally:
        screen.process.kill()
    return SimpleNamespace(code=code, text=screen.text, state=state(hub), asked=list(hub.wire.asked),
                           wizard=hub.get(SCREEN)["wizard"], **heard)


def test_a_pipe_the_end_of_the_input_and_a_wrong_owner_change_nothing(empty):
    assert empty.piped.code == nerva.EXIT_USAGE and "needs a terminal" in empty.piped.err and empty.piped.out == ""
    assert empty.ended.code == nerva.EXIT_FAILED and "What was finished is saved" in empty.ended.err
    assert empty.stranger.code == nerva.EXIT_AUTH and "Which one?" not in empty.stranger.all
    assert empty.untouched == empty.before


def test_the_check_of_an_empty_hub_fails_names_the_model_and_shows_every_integration_as_not_connected(empty):
    table = json.loads(empty.table.out)
    assert empty.table.code == nerva.EXIT_FAILED and (table["ready"], table["missing"]) == (False, ["Model"])
    states = {row["name"]: row["state"] for row in table["rows"]}
    assert {states[name] for name in ("Telegram Bot", "Gmail API", "A cloud model provider")} == {"not connected"}
    assert "nerva setup model goes on from here" in empty.check.out


def test_a_provider_key_that_does_not_work_is_taken_out_again_and_never_printed(empty):
    said = empty.key
    assert "OpenRouter at openrouter.ai" in said.out and "Stored, encrypted" in said.out and "Taken out." in said.out
    assert CLOUD_KEY not in said.all and empty.after_key["keys"] == []
    assert said.code == nerva.EXIT_FAILED                    # no model yet


def test_a_model_that_does_not_do_the_first_task_is_not_called_ready(empty):
    said = empty.broken
    assert "gone:1b answers from now on." in said.out and "Working." in said.out
    assert "The first task is not done: No model has answered in that conversation yet." in said.err
    assert said.code == nerva.EXIT_FAILED and "a first task that works" in said.out
    assert "Nerva can answer." not in said.out and "test_chat" not in empty.after_broken["steps"]


@pseudo_terminal_posix
def test_setup_over_a_terminal_ends_with_a_working_model_bot_and_tools_and_a_check(walked, hub):
    assert walked.code == nerva.EXIT_OK
    assert "No model was found on this computer." in walked.model
    assert MODEL in walked.card and hub.wire.url in walked.card and walked.pulled_unasked == []
    assert f"{MODEL} is here." in walked.here
    assert "That is not a bot token." in walked.mistyped and "Nothing was stored" in walked.mistyped
    assert "Now write to @fixture_bot in Telegram" in walked.tools
    assert "Gmail API: not connected, needs Google OAuth" in walked.tools
    assert "News (BBC RSS) is off now." in walked.switched
    assert "memory.recall_enabled: False -> True" in walked.receipt
    assert f"{MODEL} answers." in walked.table and [row[2] for row in walked.asked] == [MODEL]
    shown = walked.table[walked.table.index("What works now"):]
    for line in (r"Nerva +ready", rf"Model +ready +{MODEL} \(ollama\)", r"First task +done", r"Asking first +ask",
                 r"Telegram Bot +connected", r"Gmail API +not connected +needs Google OAuth", r"News \(BBC RSS\) +off",
                 r"Research the web +ready", r"Weather \(wttr.in\) +ready"):
        assert re.search(rf"^  {line}", shown, re.M), (line, shown)
    assert "SyntheticBotValue" not in walked.text                       # neither echoed nor printed


@pseudo_terminal_posix
def test_what_was_answered_in_the_terminal_is_what_the_hub_has(walked):
    now = walked.state
    assert (now["model"], now["posture"], now["mode"]) == (MODEL, "companion_wave1", "ask")
    assert now["telegram"]["TELEGRAM_BOT_TOKEN"] is True and now["plugins"]["news"] is False
    assert walked.wizard["complete"] is True                 # the desktop does not ask again


@pseudo_terminal_posix
def test_quick_asks_nothing_on_a_hub_where_nothing_is_missing(walked, hub):
    before = state(hub)
    done = cli(hub, "setup", "--quick", answers="")          # one question would end the input
    assert done.code == nerva.EXIT_OK, done.all
    assert done.out.count("nothing is missing") == 5 and "What works now" in done.out
    assert state(hub) == before


def test_a_hub_of_this_folder_on_another_port_is_found_and_no_second_one_is_offered(hub):
    done = cli(hub, "setup", "approvals", answers="\n", address={"JARVIS_PORT": str(free_port())})
    assert "When Nerva has to ask you first." in done.out and "Start it now" not in done.err
    assert "What works now" in done.out


@pseudo_terminal_posix
def test_one_section_can_be_done_again_and_enter_keeps_what_is_set(walked, hub):
    held = state(hub)["mode"]
    kept = cli(hub, "setup", "approvals", answers="\n")
    assert kept.code == nerva.EXIT_OK and f"{held} (now)" in kept.out and state(hub)["mode"] == held
    changed = cli(hub, "setup", "approvals", answers="9\n1\n")
    assert "That is not one of the choices." in changed.out and state(hub)["mode"] == "auto"
    assert "Model." not in changed.out and "What works now" in changed.out


# ── a hub that is not there, or that will not do it ──────────────────────────


def _nowhere(tmp_path, answers):
    out, err = io.StringIO(), io.StringIO()
    context = nerva.Context(environ={"JARVIS_HOME": str(tmp_path / "data"), "JARVIS_PORT": str(free_port())},
                            inp=io.StringIO(answers), out=out, err=err, secret_reader=lambda prompt: "")
    return nerva.main(["setup"], context=context), out.getvalue(), err.getvalue()


def test_without_a_hub_it_offers_to_start_one_and_starts_none_after_a_no(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(hub_cmd, "start", lambda ns, ctx: started.append(ns) or 1)
    code, out, err = _nowhere(tmp_path, "n\n")
    assert code == nerva.EXIT_NO_HUB and started == [] and "Start it now, in the background?" in err
    assert "Nothing was changed." in out and not (tmp_path / "data").exists()
    code, _out, _err = _nowhere(tmp_path, "\n")
    assert code == 1 and len(started) == 1 and started[0].port is None     # its own words say why it did not start


class _Fake:
    base_url = "http://127.0.0.1:8080"

    def __init__(self, **routes):
        self.routes, self.calls = routes, []

    def request(self, method, path, body=None, **_more):
        self.calls.append((method, path, body))
        answer = self.routes[path.rsplit("/", 1)[1].replace("-", "_")]
        if isinstance(answer, HubError):
            raise answer
        return answer

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, body=None, **_more):
        return self.request("POST", path, body)


def _asked(fake, step, answers):
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(environ={}, inp=io.StringIO(answers), out=out, err=err, client_factory=lambda env: fake)
    step(ctx)
    return out.getvalue(), err.getvalue()


def test_an_ollama_on_another_computer_of_the_owner_is_offered_and_not_called_silent():
    """The hub asks only an Ollama on this computer for its own list (downloads stay here)."""
    address = "http://192.168.1.20:11434"
    fake = _Fake(model_plan={"ollama": {"present": False, "url": address, "models": [], "reason": "ollama_url_not_loopback"}},
                 local={"models": [{"id": MODEL, "provider": "ollama", "available": True}], "active": ""},
                 switch={"ok": True}, funnel={"ok": True})
    out, _err = _asked(fake, setup_cmd._model, "1\n")
    assert f"1. {MODEL}  (ollama)" in out and f"{MODEL} answers from now on." in out
    assert f"Ollama at {address} is on another computer" in out and "does not answer" not in out


@pytest.mark.parametrize("ready, said", [(False, "loads with the next message"), (None, "does not say whether it is loaded")])
def test_a_server_that_lists_the_model_and_does_not_say_what_is_loaded_can_be_asked(ready, said):
    screen = {"install": {"ready": True}, "wizard": {}, "optional_integrations": [], "starter_outcomes": [],
              "model": {"ready": ready, "loads_on_use": True, "selected_model": MODEL, "selected_provider": "lm-studio"}}
    fake = _Fake(command_center=screen, mode={"mode": "auto"}, plugins={"plugins": []})
    ctx = nerva.Context(environ={}, inp=io.StringIO(), out=io.StringIO(), err=io.StringIO(), client_factory=lambda env: fake)
    table = setup_cmd._table(ctx)
    row = next(row for row in table["rows"] if row["name"] == "Model")
    assert table["ready"] is True and said in row["detail"]


def test_when_downloads_are_switched_off_it_names_the_command_to_type_instead():
    fake = _Fake(model_pull={"ok": False, "enabled": False, "status": "disabled"})
    out, _err = _asked(fake, lambda ctx: setup_cmd._download(ctx, "pocket:1b"), "\n")
    assert "ollama pull pocket:1b" in out and len(fake.calls) == 1


def test_a_download_the_kernel_refuses_says_why_and_is_no_missing_sign_in():
    fake = _Fake(model_pull=HubError(403, "size_cap_exceeded"))
    _out, err = _asked(fake, lambda ctx: setup_cmd._download(ctx, ""), "huge:400b\n")
    assert err.endswith("The download was not started: size_cap_exceeded\n")


class _Provider(_Fake):
    """A hub with one provider, which wants two things confirmed before it takes the key and one before it is used."""

    ROW = {"id": "model.acme", "kind": "model", "display_name": "Acme", "facts": {"host": "acme.example", "receives": "your chats"},
           "key": {"set": False, "editable": True}, "default_model": "acme-1"}

    def request(self, method, path, body=None, **_more):
        self.calls.append((method, path, dict(body or {})))
        if path.endswith("/key"):
            if not body.get("same_key"):
                raise HubError(409, "ACME_API_KEY is also read by Other.", code="shared_key")
            if not body.get("acknowledge_training"):
                raise HubError(409, "Acme may train on what you send.", needs=["acknowledge_training"])
            return {"ok": True, "applied": "now"}
        if path.endswith("/test"):
            return {"test": {"ok": True, "message": "Acme accepted the key."}}
        if path.endswith("/use"):
            if not body.get("confirm_expensive"):
                raise HubError(409, "It costs 80 USD per million tokens.", needs=["confirm_expensive"])
            return {"ok": True, "model": body["model"]}
        return {"integrations": [self.ROW]}


def _used(answers):
    fake = _Provider()
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(environ={}, inp=io.StringIO(answers), out=out, err=err, client_factory=lambda env: fake,
                        secret_reader=lambda prompt: CLOUD_KEY)
    return setup_cmd._provider(ctx, "model"), fake.calls, out.getvalue() + err.getvalue()


def test_a_provider_is_used_only_after_each_warning_of_the_hub_was_read_and_accepted():
    chosen, calls, said = _used("1\ny\ny\n\ny\n")
    assert chosen is True and CLOUD_KEY not in said
    for warning in ("ACME_API_KEY is also read by Other.", "Acme may train on what you send.", "It costs 80 USD per million tokens."):
        assert warning in said
    assert calls[-1] == ("POST", "/api/admin/integrations/model.acme/use", {"model": "acme-1", "confirm_expensive": True})
    chosen, calls, said = _used("1\nn\n")
    assert chosen is False and "The key was not stored." in said and len(calls) == 2


def test_what_a_hub_or_a_provider_says_cannot_move_the_cursor():
    assert setup_cmd._text("fine\x1b[2J\r\nY\u202e") == "fine [2J  Y"
