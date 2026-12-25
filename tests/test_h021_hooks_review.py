"""H021 — the owner allows hooks from the terminal, each one shown whole and answered by itself.

One booted hub; the command is ``nerva hooks review`` as typed, its answers go through the hub's own
decision route, and what runs afterwards is read back from the hub."""

import argparse
import io
import time

import pytest

from agents.cli import nerva
from agents.cli.client import HubError
from tests.support.trusted_python import trusted_dir, trusted_python
from tests.test_h514_hooks_on_a_running_hub import ADMIN, SCRIPT, hub  # noqa: F401


class Terminal(io.StringIO):
    def isatty(self):
        return True


class Client:
    """The command's own client, answered by the booted hub."""

    def __init__(self, http):
        self.http = http

    def _answer(self, reply):
        if reply.status_code >= 400:
            raise HubError(reply.status_code, str(reply.json().get("reason") or reply.json().get("detail")))
        return reply.json()

    def get(self, path):
        return self._answer(self.http.get(path))

    def post(self, path, body=None):
        return self._answer(self.http.post(path, json=body or {}))


@pytest.fixture
def owner(hub, tmp_path):  # noqa: F811
    """Three hooks wait: one per script, none approved."""
    folder, made = trusted_dir(tmp_path / "hooks"), []

    class Owner:
        scripts = []

        def nerva(self, *words, typed=None):
            out, err = io.StringIO(), io.StringIO()
            ctx = nerva.Context(environ={}, out=out, err=err, client_factory=lambda _env: Client(hub),
                                inp=io.StringIO() if typed is None else
                                typed if isinstance(typed, Terminal) else Terminal(typed))
            return nerva.main(list(words), context=ctx), out.getvalue(), err.getvalue()

        def status(self, *expected):
            """Each hook's state once the hub has carried out what was decided."""
            deadline = time.monotonic() + 15
            while True:
                rows = {row["id"]: row["status"] for row in hub.get("/api/hooks").json()["hooks"]}
                here = tuple(rows.get(ident) for ident in made)
                if here == expected or time.monotonic() > deadline:
                    return here
                hub.portal.call(hub.orch.autonomy.tick)

    owner = Owner()
    for number in range(3):
        script = folder / f"hook{number}.py"
        script.write_text(SCRIPT + f"# number {number}\n", encoding="utf-8")
        script.chmod(0o644)
        reply = hub.post("/api/hooks", json={"event": "tool.before", "guard": number == 0, "matcher": "echo",
                                             "argv": [trusted_python(), str(script), str(tmp_path / "out")]})
        assert reply.status_code == 202, reply.text
        made.append(reply.json()["hook"]["id"])
        owner.scripts.append(script)
    owner.ids = made
    yield owner
    for ident in made:
        hub.delete(f"/api/hooks/{ident}")


def test_each_waiting_hook_is_shown_whole_and_gets_its_own_answer(hub, owner):  # noqa: F811
    code, out, shown = owner.nerva("hooks", "review", typed="a\nr\n\n")
    assert owner.status("active", "pending", "pending") == ("active", "pending", "pending")
    files = {row["id"]: row["files"] for row in hub.get("/api/hooks").json()["hooks"]}
    for ident, script in zip(owner.ids, owner.scripts, strict=True):
        [bound] = [row for row in files[ident] if row["path"] == str(script)]
        assert f"{script} · {bound['size']} bytes · sha256 {bound['sha256']}" in shown
    assert "tool.before: " in shown and shown.count("As a guard, a hook that fails") == 1
    first, second, third = out.strip().splitlines()
    assert first.startswith(f"{owner.ids[0]}  tool.before  allowed: ")
    assert second == f"{owner.ids[1]}  tool.before  not allowed"
    assert third == f"{owner.ids[2]}  tool.before  still waits, and does not run"
    assert code == 1                                       # one is still waiting
    # The next review asks about that one alone, and then there is nothing left to ask.
    code, out, shown = owner.nerva("hooks", "review", typed="r\n")
    assert code == 0 and str(owner.scripts[2]) in shown and str(owner.scripts[1]) not in shown
    assert owner.nerva("hooks", "review", typed="a\n")[1].strip() == "no hook waits for your approval"
    assert owner.status("active", "pending", "pending") == ("active", "pending", "pending")


@pytest.mark.parametrize("typed", [None, "", "yes\nall\ny\n"])
def test_nobody_at_the_terminal_and_no_clear_answer_approve_nothing(hub, owner, typed):  # noqa: F811
    code, _out, err = owner.nerva("hooks", "review", typed=typed)
    hub.portal.call(hub.orch.autonomy.tick)
    assert code == 1 and owner.status(*["pending"] * 3) == ("pending",) * 3
    assert ("Each needs its own answer" in err) is (typed is None)


def test_a_script_that_changed_after_its_card_is_not_switched_on(hub, owner):  # noqa: F811
    owner.scripts[0].write_text(SCRIPT + "# edited after the card\n", encoding="utf-8")
    owner.nerva("hooks", "review", typed="a\na\n\n")
    assert owner.status("pending", "active", "pending") == ("pending", "active", "pending")
    listed = owner.nerva("hooks", "list")[1]
    assert listed.count("its files changed after the card was made") == 1


def test_a_postponed_hook_is_asked_about_again_until_it_gets_an_answer(hub, owner):  # noqa: F811
    code, out, _shown = owner.nerva("hooks", "review", typed="d\nr\nr\n")
    assert code == 1 and out.splitlines()[0].endswith("still waits, and does not run")
    # Nobody at the terminal: it is still counted as waiting, not as nothing to do.
    code, _out, err = owner.nerva("hooks", "review")
    assert code == 1 and err.startswith("1 hook(s) wait.")
    code, _out, shown = owner.nerva("hooks", "review", typed="a\n")
    assert code == 0 and str(owner.scripts[0]) in shown and str(owner.scripts[1]) not in shown
    assert owner.status("active", "pending", "pending") == ("active", "pending", "pending")


def test_a_hook_answered_elsewhere_during_the_review_is_not_said_to_wait(hub, owner):  # noqa: F811
    [ident] = [row["task_id"] for row in hub.get("/api/hooks").json()["hooks"] if row["id"] == owner.ids[0]]

    class AcceptedInTheHud(Terminal):
        def readline(self, *args):
            hub.post(f"/autonomy/tasks/{ident}/decision", json={"action": "accept"})
            return super().readline(*args)

    code, out, _shown = owner.nerva("hooks", "review", typed=AcceptedInTheHud("r\nr\n\n"))
    assert owner.status("active", "pending", "pending") == ("active", "pending", "pending")
    first, second, third = out.splitlines()
    assert first == f"{owner.ids[0]}  tool.before  answered elsewhere meanwhile: `nerva hooks list` shows its state"
    assert second.endswith("  not allowed") and third.endswith("  still waits, and does not run")
    assert code == 1                                       # the third one still waits


@pytest.fixture
def crowded(hub):  # noqa: F811
    """More decisions of other kinds than one page of the inbox holds, all older than the hooks."""
    queue = hub.orch.autonomy_queue
    made = [queue.enqueue("jarvis", "test.other", f"other decision {number}") for number in range(101)]
    yield
    for ident in made:
        assert hub.post(f"/autonomy/tasks/{ident}/decision", json={"action": "reject"}).status_code == 200


def test_a_hook_behind_a_full_inbox_is_still_asked_about(hub, crowded, owner):  # noqa: F811
    code, _out, shown = owner.nerva("hooks", "review", typed="r\nr\nr\n")
    assert code == 0 and all(str(script) in shown for script in owner.scripts)
    assert "other decision" not in shown


def _options(parser, words=()):
    """Every option of every command, as (the command's words, the option)."""
    for action in parser._actions:
        yield from ((words, name) for name in action.option_strings)
        if isinstance(action, argparse._SubParsersAction):
            for word, child in action.choices.items():
                yield from _options(child, (*words, word))


#: Options with the word in their name that are about something else. ``provider package stage --hook``
#: names the request-shaping functions a model provider's package offers; the package waits for its own
#: approval by hash and no owner hook is defined or approved by it (H361).
OTHER_HOOKS = {(("provider", "package", "stage"), "--hook")}


def test_no_command_takes_a_switch_that_approves_hooks_unseen():
    options = set(_options(nerva.build_parser()))
    assert {row for row in options if "hook" in row[1]} == OTHER_HOOKS
    # Nor one under another name: these are all the options the hook commands take.
    assert {name for words, name in options if words[:1] == ("hooks",)} == {
        "-h", "--help", "--json", "--matcher", "--guard", "--timeout", "--name", "--replaces", "--tool",
        "--payload-file"}
    assert ADMIN["X-Admin-Token"]                          # the hub above asks for the owner's credential


@pytest.mark.parametrize("words", [["hooks", "review"], ["chat"], ["mcp", "catalog"], ["acp"]])
def test_the_reference_products_switch_is_refused_as_typed(words, capsys):
    with pytest.raises(SystemExit) as stopped:
        nerva.build_parser().parse_args([*words, "--accept-hooks"])
    assert stopped.value.code == 2
    assert "unrecognized arguments: --accept-hooks" in capsys.readouterr().err
