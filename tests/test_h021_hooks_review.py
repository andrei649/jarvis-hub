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
                                inp=io.StringIO() if typed is None else Terminal(typed))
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


def test_no_command_takes_a_switch_that_approves_hooks_unseen():
    def options(parser):
        for action in parser._actions:
            yield from action.option_strings
            if isinstance(action, argparse._SubParsersAction):
                for child in action.choices.values():
                    yield from options(child)

    assert not {name for name in options(nerva.build_parser()) if "hook" in name}
    assert ADMIN["X-Admin-Token"]                          # the hub above asks for the owner's credential
