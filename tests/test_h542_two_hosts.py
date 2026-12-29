"""H056, H542: ``nerva acp`` in two real editors, Neovim with CodeCompanion and Emacs with agent-shell.

Each editor is the program itself, without a window, with the settings docs/ACP_EDITORS.md gives a person
(tests/acp_editors). It starts ``nerva acp``, which talks to a real hub on loopback with a scripted model. What
is checked is what stands in the editor's own chat, what is on the disk and what the model was sent.

The editors are not in the repository: ``python scripts/acp_editor_qualify.py`` fetches them and runs this file,
and so does .github/workflows/h542-acp-editors.yml. Without them the file is skipped; the same steps with an
editor of our own are in test_h056_editor_lifecycle.py and test_h542_editor_profile.py, which always run.
"""
from __future__ import annotations

import pytest

from agents.core import turn_steer
from agents.core.kernel import plan_mode
from tests.support.acp_editors import EDITORS, Emacs, Neovim
from tests.terminal_chat_rig import OWNER, TOKEN, served, tool, until
from tests.test_h542_editor_profile import EVERY_HUB_HAS, MAY_ALSO_HAVE

pytestmark = [pytest.mark.timeout(300), pytest.mark.skipif(
    EDITORS is None, reason="needs Neovim and Emacs with their plugins: python scripts/acp_editor_qualify.py")]


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    home = tmp_path_factory.mktemp("two-hosts")
    with pytest.MonkeyPatch.context() as patch:
        for name in ("TARGETS", "LOCAL_HOST"):
            patch.setenv(f"JARVIS_TERMINAL_{name}", "1")
        patch.setenv("JARVIS_TERMINAL_LOCAL_ROOTS", str(home / "files"))
        yield from _hub(home)


def _hub(home):
    with served(home) as running:
        running.token_file = home / "admin-token"
        running.token_file.write_text(TOKEN, encoding="utf-8")
        running.token_file.chmod(0o600)
        yield running


@pytest.fixture(scope="module", params=[Neovim, Emacs], ids=["neovim", "emacs"])
def editor(request, hub):
    project = hub.folder / f"shop-{request.param.__name__.lower()}"
    project.mkdir()
    running = request.param(hub, project, hub.home / request.param.__name__, hub.token_file)
    try:
        yield running
    finally:
        running.close()


def conversations(hub, editor) -> list[dict]:
    return hub.client.get("/api/acp/sessions", params={"cwd": str(editor.project)}, headers=OWNER).json()["sessions"]


def cards(hub) -> list[dict]:
    return hub.client.get("/autonomy/approvals", headers=OWNER).json()["pending"]


def tick(hub, card: int) -> None:
    """Run what was accepted now: this hub's own timers stand still."""
    hub.client.portal.call(lambda: hub.orch.autonomy.tick(limit=5, task_id=card))


def test_a_conversation_is_opened_prompted_closed_and_resumed(hub, editor):
    (editor.project / "till.txt").write_text("drawer 7\n", encoding="utf-8")
    sid = editor.open_chat()
    hub.model.play(tool("file_read", path=str(editor.project / "till.txt")), ["The drawer is ", "number 7."])
    editor.send("which drawer is it?")
    editor.shows("The drawer is number 7.")
    assert "drawer 7" in hub.model.asked[-1]                       # the tool ran in the editor's folder
    assert EVERY_HUB_HAS <= hub.model.offered[0] <= EVERY_HUB_HAS | MAY_ALSO_HAVE

    editor.close_chat()
    until(lambda: not any(row["live"] for row in conversations(hub, editor)))
    assert editor.reopen() == sid
    hub.model.play(["As I said, ", "seven."])
    editor.send("and once more?")
    editor.shows("As I said, seven.")
    assert "which drawer is it?" in hub.model.asked[-1] and "The drawer is number 7." in hub.model.asked[-1]
    assert hub.model.offered[0] <= EVERY_HUB_HAS | MAY_ALSO_HAVE
    editor.close_chat()


def test_a_read_shows_its_file_and_lines_and_a_running_answer_takes_words(hub, editor):
    code = editor.project / "a.py"
    code.write_text("".join(f"line {n}\n" for n in range(1, 61)), encoding="utf-8")
    editor.open_chat()
    hub.model.play(tool("file_read", "one", path=str(code), line_offset=10, line_limit=31), hub.model.HOLD,
                   tool("file_read", "two", path=str(code), line_offset=50, line_limit=2), ["It is ", "read."])
    editor.send("read the middle")
    assert hub.model.held.wait(20), editor.said()
    editor.shows("a.py:10-40" if isinstance(editor, Emacs) else "**Read** a.py")     # CodeCompanion names the file
    if isinstance(editor, Emacs):                                  # CodeCompanion sends nothing while an answer runs
        editor.steer("mind the shelf")
        editor.shows("mind the shelf")
        until(lambda: any(turn.issued for turn in turn_steer._live), said=editor.said)
    hub.model.go.set()
    editor.shows("It is read.")
    if isinstance(editor, Emacs):
        editor.shows("a.py:50-51")
        assert hub.model.asked[-1].count("mind the shelf") == 1
        assert "declined" not in editor.screen()
    editor.close_chat()


def test_read_only_is_chosen_in_the_editor_and_left_again(hub, editor):
    kept = editor.project / "kept.txt"
    sid, store = editor.open_chat(), plan_mode.default_store()
    editor.choose_mode("Read only")
    until(lambda: store.is_active(sid), said=editor.said)
    hub.model.play(tool("file_write", path=str(kept), content="x\n"), ["I may only read."])
    editor.send("write the file")
    editor.shows("I may only read.")
    assert not cards(hub) and not kept.exists()
    editor.choose_mode("Default")
    until(lambda: not store.is_active(sid), said=editor.said)
    editor.close_chat()


def test_an_edit_is_shown_and_written_when_the_person_accepts_it(hub, editor):
    price = editor.project / "price.txt"
    price.write_text("price = 5\n", encoding="utf-8")
    editor.open_chat()
    hub.model.play(tool("file_patch", path=str(price), old_text="price = 5", new_text="price = 9"), ["I asked you."])
    editor.send("raise the price")
    screen = editor.asks("price.txt")
    if editor.name.startswith("Neovim"):                          # the diff stands in the chat, beside the keys
        assert "-price = 5" in screen and "+price = 9" in screen
    assert price.read_text(encoding="utf-8") == "price = 5\n"      # nothing before the answer
    [card] = cards(hub)
    editor.accept()
    until(lambda: not cards(hub), said=editor.said)
    tick(hub, card["id"])
    until(lambda: price.read_text(encoding="utf-8") == "price = 9\n", said=editor.said)
    editor.close_chat()


def test_a_command_is_shown_whole_and_a_no_stops_it(hub, editor):
    editor.open_chat()
    command = f"touch {editor.project}/made: && printf 'one, two and three' | sort --reverse | tee -a list.txt"
    hub.model.play(tool("terminal_run", command=command, cwd=str(editor.project)), ["I asked you."])
    editor.send("make the list")
    until(lambda: cards(hub), said=editor.said)
    editor.until(lambda: "tee -a list.txt" in editor.screen(), "never showed the end of the command")
    shown = editor.screen().replace(str(editor.project), "").replace(str(editor.project.resolve()), "")
    assert "made: && printf 'one, two and three' | sort --reverse | tee -a list.txt" in shown
    editor.refuse()
    until(lambda: not cards(hub), said=editor.said)
    assert not list(editor.project.glob("made*"))
    editor.close_chat()


def test_a_running_answer_and_a_waiting_edit_are_cancelled(hub, editor):
    sid = editor.open_chat()
    hub.model.play(["Counting: one.\n", hub.model.HOLD, "two three"])
    editor.send("count slowly")
    assert hub.model.held.wait(20), editor.said()                    # the answer is only half written
    editor.stop()
    kept = until(lambda: next((row for row in hub.client.get(
        f"/sessions/{sid}/transcript", headers=OWNER).json()["turns"] if row.get("interrupted_reply")), None))
    assert kept["content"] == "count slowly"                       # the hub stopped writing it too
    hub.model.go.set()

    secret = editor.project / "never.txt"
    hub.model.play(tool("file_write", path=str(secret), content="x\n"), ["I asked you."])
    editor.send("write the file")                                  # the same conversation goes on
    editor.asks("never.txt")
    assert len(cards(hub)) == 1
    editor.stop(asked=True)
    until(lambda: not cards(hub), said=editor.said)
    assert not secret.exists() and "two three" not in editor.screen()
    assert editor.conversation() == sid
    editor.close_chat()
