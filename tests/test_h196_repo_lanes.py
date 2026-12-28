"""H196: the owner makes a lane in a repository from a base branch and attaches a chat to it.

One booted hub serves the file, with a scripted model on loopback and real repositories. The
projects, lanes and chats go through the routes the chat page's side column calls, the edits
through ``/chat`` and their approval cards.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from agents.core import estop, git_actions, settings_db, worktrees
from tests.test_d05_session_checkouts import IDENTITY, OWNER, _git, hub  # noqa: F401  (the booted hub)

USER = {"X-User-Token": "d05-user"}


class Board:
    """A repository of its own with the branches main and release, as a stored project."""

    def __init__(self, hub, name: str):
        self.hub, self.repo = hub, hub.root / "h196" / name
        self.repo.mkdir(parents=True)
        _git(self.repo, "init", "-q", "-b", "main")
        self.release = self.commit("release")
        _git(self.repo, "branch", "release")
        self.main = self.commit("main")
        made = self.post("/api/projects", name=f"The {name}", folder=str(self.repo))
        assert made.status_code == 200, made.text
        self.id = made.json()["id"]

    def commit(self, text: str) -> str:
        (self.repo / "app.txt").write_text(text, encoding="utf-8")
        _git(self.repo, "add", ".")
        _git(self.repo, *IDENTITY, "commit", "-q", "-m", text)
        return _git(self.repo, "rev-parse", "HEAD")

    def post(self, url: str, **body):
        return self.hub.client.post(url, headers=OWNER, json=body)

    def lane(self, name: str, **body):
        return self.post(f"/api/projects/{self.id}/lanes", name=name, **body)

    def attach(self, name: str, chat: str | None):
        return self.post(f"/api/projects/{self.id}/lanes/{name}/attach", session_id=chat)

    def remove(self, name: str, **body):
        return self.post(f"/api/projects/{self.id}/lanes/{name}/remove", **body)

    def tree(self, name: str) -> Path:
        return self.repo / ".worktrees" / name

    def shown(self) -> dict:
        answer = self.hub.client.get(f"/api/projects/{self.id}", headers=OWNER)
        assert answer.status_code == 200, answer.text
        return answer.json()["repos"][0]

    def lanes(self) -> dict[str, dict]:
        return {lane["name"]: lane for lane in self.shown()["lanes"]}

    def say(self, chat: str, text: str) -> str:
        answer = self.post("/chat", message=text, session_id=chat)
        assert answer.status_code == 200, answer.text
        return answer.json()["reply"]


@pytest.fixture
def board(hub, request):  # noqa: F811
    settings_db.put_category("llm", {"kanban": True, "project_dir": str(hub.root / "app")})
    hub.orch.load_runtime_settings()
    return Board(hub, request.node.name.removeprefix("test_")[:40])


def _projects(hub) -> dict:  # noqa: F811
    answer = hub.client.get("/api/projects", headers=OWNER)
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_a_lane_from_a_chosen_base_gets_a_chat_whose_file_tools_work_there(hub, board):  # noqa: F811
    branches = {row["name"]: row for row in board.shown()["branches"]}
    assert set(branches) == {"main", "release"} and branches["main"]["current"]
    made = board.lane("fix", base="release")
    assert made.status_code == 200, made.text
    assert made.json()["branch"] == "nerva/fix" and made.json()["session_id"] is None
    tree = board.tree("fix")
    assert _git(tree, "rev-parse", "HEAD") == board.release and "release" in board.lanes()["fix"]["begun"]

    chat, other = hub.new_chat("h196-one"), hub.new_chat("h196-two")
    assert board.attach("fix", chat).status_code == 200
    assert [each["id"] for each in board.lanes()["fix"]["chats"]] == [chat]

    # The chat reads the release version, and its card names the lane.
    hub.model.requests.clear()
    hub.ask(chat, ("file_read", {"path": "app.txt"}))
    assert "release" in json.dumps(hub.model.requests[-1]["messages"][-3:])
    [card] = hub.ask(chat, ("file_write", {"path": "app.txt", "content": "fixed"}))
    args = hub.orch.autonomy_queue.get(card).payload["args"]
    assert args["path"] == str(tree / "app.txt") and args["tree"] == str(tree)
    hub.accept(card)
    assert (tree / "app.txt").read_text(encoding="utf-8") == "fixed"
    assert (board.repo / "app.txt").read_text(encoding="utf-8") == "main"
    assert board.lanes()["fix"]["changed"] == 1

    # One chat at a time; the other hears which one has it.
    held = board.attach("fix", other)
    assert held.status_code == 409 and chat in held.json()["detail"]
    # Without a chat named, that is the chat the lane is gone on with.
    assert board.attach("fix", None).json()["session_id"] == chat

    # What only the lane holds keeps it, with the chat and without.
    assert board.remove("fix").status_code == 409
    assert board.post("/api/git/worktrees/leave", session_id=chat).status_code == 200
    kept = board.remove("fix")
    assert kept.json()["error"] == "uncommitted_changes" and tree.is_dir()
    assert board.lanes()["fix"]["chats"] == []
    [card] = hub.ask(chat, ("file_write", {"path": "outside.txt", "content": "x"}))
    assert hub.orch.autonomy_queue.get(card).payload["args"].get("tree") is None

    _git(tree, "checkout", "-q", "--", "app.txt")
    gone = board.remove("fix")
    assert gone.status_code == 200 and gone.json()["branch"] == "nerva/fix" and not tree.exists()
    assert board.lanes() == {}


def test_a_lane_is_made_with_a_new_chat_or_with_this_one_and_a_chat_moves_between_projects(hub, board):  # noqa: F811
    made = board.lane("own", base="main", chat="new").json()
    fresh = made["session_id"]
    assert fresh and worktrees.session_tree(fresh)["path"] == made["path"]

    second = Board(hub, "moves-to")
    chat = hub.new_chat("h196-moves")
    first = board.lane("here", chat="this", session_id=chat).json()
    assert first["session_id"] == chat and first["not_attached"] == ""
    moved = second.lane("there", base="release", chat="this", session_id=chat).json()
    assert moved["left"] == first["path"]
    assert board.lanes()["here"]["chats"] == [] and [c["id"] for c in second.lanes()["there"]["chats"]] == [chat]

    # The commands of the chat speak of the project it works in, and leaving names a way back that works.
    listed = board.say(chat, "/worktree list")
    assert str(second.repo) in listed and "there" in listed
    assert "Projects, beside the chat page" in board.say(chat, "/worktree off")
    assert second.attach("there", chat).status_code == 200
    # In a lane of the project folder itself, /worktree use is the way back, as before.
    board.say(chat, "/worktree off")
    board.say(chat, "/worktree new h196-default")
    assert "/worktree use h196-default" in board.say(chat, "/worktree off")


def test_a_chat_leaves_a_lane_whose_project_cannot_be_reached_any_more(hub, board, monkeypatch):  # noqa: F811
    settings_db.put_category("llm", {"project_dir": ""})             # as shipped
    hub.orch.load_runtime_settings()
    second = Board(hub, "not-shared-now")
    one, two = hub.new_chat("h196-deleted"), hub.new_chat("h196-not-shared")
    for project, chat in ((board, one), (second, two)):
        assert project.lane("lost", chat="this", session_id=chat).json()["session_id"] == chat

    shutil.rmtree(board.repo)
    assert "/worktree off moves it back" in board.say(one, "/worktree")
    assert "gone already" in board.say(one, "/worktree off") and worktrees.session_tree(one) is None
    # The folder is there and no longer among the owner's: "/worktree use" would not find the lane.
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(hub.root / "app"))
    left = second.say(two, "/worktree off")
    assert "Projects, beside the chat page" in left and "/worktree use" not in left and worktrees.session_tree(two) is None


def test_a_lane_that_cannot_take_its_chat_is_there_and_says_why(hub, board):  # noqa: F811
    made = board.lane("empty", chat="this", session_id="h196-nobody")
    assert made.status_code == 200 and "not there" in made.json()["not_attached"] and made.json()["session_id"] is None
    assert board.tree("empty").is_dir() and hub.orch.checkpoints.session_row("h196-nobody") is None

    put_away = hub.new_chat("h196-archived")
    hub.orch.checkpoints.create_session_record(put_away)
    assert hub.client.post(f"/sessions/{put_away}/archive", headers=OWNER, json={}).status_code == 200
    hub.new_chat("h196-current")
    assert board.attach("empty", put_away).json()["error"] == "chat_archived"
    assert board.attach("never-made", hub.new_chat("h196-x")).status_code == 409
    assert not board.tree("never-made").exists()


def test_a_chat_that_is_answering_is_not_moved(hub, board, monkeypatch):  # noqa: F811
    from contextlib import asynccontextmanager

    chat = hub.new_chat("h196-busy")
    board.lane("busy")

    @asynccontextmanager
    async def taken(*_args, **_kwargs):
        yield False

    monkeypatch.setattr(hub.orch, "turn_lease", taken)
    assert board.attach("busy", chat).json()["error"] == "session_busy"
    assert worktrees.session_tree(chat) is None


@pytest.mark.parametrize("base", ["nowhere", "--upload-pack=x", "main..release"])
def test_a_base_that_is_no_commit_makes_no_lane(board, base):
    refused = board.lane("bad", base=base)
    assert refused.status_code == 409 and refused.json()["detail"] and not board.tree("bad").exists()
    assert _git(board.repo, "branch", "--list", "nerva/*") == ""


def test_a_name_in_use_again_says_what_to_do_and_that_works(board):
    board.lane("again", base="release")
    tree = board.tree("again")
    assert "Attach the chat to it" in board.lane("again").json()["detail"]
    (tree / "more.txt").write_text("x", encoding="utf-8")
    _git(tree, "add", ".")
    _git(tree, *IDENTITY, "commit", "-q", "-m", "more")
    kept = board.remove("again")
    assert kept.json()["error"] in ("unpushed_commits", "push_state_unknown") and tree.is_dir()
    _git(board.repo, "worktree", "remove", str(tree))
    refused = board.lane("again", base="main")
    assert refused.json()["error"] == "branch_exists" and "where the project is now" in refused.json()["detail"]
    assert board.lane("again").status_code == 200 and (tree / "more.txt").is_file()


def test_files_that_git_ignores_are_listed_before_a_lane_goes_and_archived_with_it(board):
    (board.repo / ".gitignore").write_text(".env\nnode_modules/\n", encoding="utf-8")
    board.commit("ignore")
    board.lane("build", base="main")
    tree = board.tree("build")
    (tree / ".env").write_text("KEY=1", encoding="utf-8")
    (tree / "node_modules").mkdir()
    (tree / "node_modules" / "x.js").write_text("x", encoding="utf-8")
    kept = board.remove("build")
    plan = kept.json()["plan"]
    assert kept.status_code == 409 and plan["files"] == [".env"] and plan["caches"] == ["node_modules"] and tree.is_dir()
    # Something changed since: the code stands for the list that was shown, and nothing goes.
    (tree / ".env").write_text("KEY=22", encoding="utf-8")
    stale = board.remove("build", confirm=plan["code"])
    assert stale.json()["error"] == "changed_since_shown" and (tree / ".env").is_file()
    done = board.remove("build", confirm=board.remove("build").json()["plan"]["code"])
    assert done.status_code == 200 and not tree.exists()
    with tarfile.open(done.json()["archive"]) as archive:
        assert [Path(name).name for name in archive.getnames()] == [".env"]


def test_two_requests_for_one_name_make_one_lane(hub, board):  # noqa: F811
    from agents.core import repo_lanes

    async def both():
        return await asyncio.gather(*(repo_lanes.make(hub.orch, board.repo, "race", base="main") for _ in range(3)),
                                    return_exceptions=True)

    done = hub.client.portal.call(both)
    assert sum(isinstance(each, dict) for each in done) == 1
    assert all(isinstance(each, (dict, git_actions.GitActionRefused)) for each in done)
    assert list(board.lanes()) == ["race"]


def test_projects_are_made_named_and_given_folders_and_a_bad_one_hides_no_other(hub, board, monkeypatch):  # noqa: F811
    more = hub.root / "h196" / "more"
    subprocess.run(["git", "init", "-q", "-b", "trunk", str(more)], check=True, timeout=20)
    assert hub.client.patch(f"/api/projects/{board.id}", headers=OWNER, json={"name": "Shop"}).status_code == 200
    assert board.post(f"/api/projects/{board.id}/folders", path=str(more)).status_code == 200
    row = next(each for each in _projects(hub)["projects"] if each["id"] == board.id)
    assert row["name"] == "Shop" and [f["path"] for f in row["folders"]] == [str(board.repo), str(more)]
    repos = hub.client.get(f"/api/projects/{board.id}", headers=OWNER).json()["repos"]
    assert [repo["path"] for repo in repos] == [str(board.repo), str(more)]
    # A repository without a commit has nothing to begin from, and says so.
    assert "no commit" in board.lane("x", repo=str(more)).json()["detail"]

    for path, error in ((str(hub.root / "h196" / "typo"), "no_folder"), ("/etc", "file_scope_outside_scope")):
        assert board.post(f"/api/projects/{board.id}/folders", path=path).json()["error"] == error
        assert board.post("/api/projects", name="Wrong", folder=path).json()["error"] == error
    assert "already belongs" in board.post("/api/projects", name="Twice", folder=str(board.repo)).json()["detail"]
    # A repository that is no folder of the project is not reached through it.
    assert board.lane("x", repo=str(hub.root / "app")).json()["error"] == "no_repository"

    other = Board(hub, "stays")
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(other.repo))
    rows = {each["id"]: each for each in _projects(hub)["projects"]}
    assert "NERVA_FILE_ROOTS" in rows[board.id]["refused"] and rows[other.id]["refused"] == ""
    assert board.lane("x").json()["error"] == "outside_file_roots"
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(hub.root))

    assert board.post(f"/api/projects/{board.id}/archive").status_code == 200
    assert board.id not in {each["id"] for each in _projects(hub)["projects"]} and board.repo.is_dir()
    assert board.lane("x").status_code == 404


def test_without_the_board_the_project_folder_still_has_lanes(hub, board):  # noqa: F811
    folder = next(each for each in _projects(hub)["projects"] if each["id"] == "folder")
    assert folder["folders"][0]["path"] == str(hub.root / "app") and not folder["stored"]
    settings_db.put_category("llm", {"kanban": False})
    hub.orch.load_runtime_settings()
    shown = _projects(hub)
    assert shown["board"] is False and [each["id"] for each in shown["projects"]] == ["folder"]
    chat = hub.new_chat("h196-folder")
    made = board.post("/api/projects/folder/lanes", name="h196-off", base="main", chat="this", session_id=chat)
    assert made.json()["session_id"] == chat and Path(made.json()["path"]).parent == hub.root / "app" / ".worktrees"
    assert "llm.kanban" in board.post("/api/projects", name="New", folder=str(board.repo)).json()["detail"]
    assert board.lane("x").status_code == 404
    assert board.post("/api/projects/folder/archive").status_code == 409


def test_the_stop_the_kernel_and_the_write_roots_each_keep_a_lane_from_being_made_or_removed(hub, board, monkeypatch):  # noqa: F811
    from agents.core.kernel import binding

    board.lane("stays")

    def refused_everywhere(word: str) -> None:
        for answer in (board.lane("no"), board.remove("stays")):
            assert answer.status_code == 409 and word in answer.json()["detail"], answer.text
        assert board.tree("stays").is_dir() and not board.tree("no").exists()

    monkeypatch.setattr(estop, "is_engaged", lambda *a, **k: True)
    refused_everywhere("emergency stop")
    monkeypatch.undo()
    monkeypatch.setenv("JARVIS_FILE_WRITE_ROOTS", str(hub.root / "app"))
    refused_everywhere("NERVA_FILE_WRITE_ROOTS")
    monkeypatch.setenv("JARVIS_FILE_WRITE_ROOTS", "")

    asked = []
    from agents.core.kernel import Decision, Verdict

    def no(action, **_kwargs):
        asked.append((action.kind, action.payload["operation"]))
        return Decision(Verdict.DENY, reason="the owner said off")

    monkeypatch.setattr(binding, "make_action_kernel", lambda _orch, **_kwargs: no)
    refused_everywhere("the owner said off")
    assert asked == [("file.write", "worktree_add"), ("file.write", "worktree_remove")]


def test_a_boards_lane_is_shown_and_not_touched_and_a_lane_whose_folder_is_gone_can_be_let_go(hub, board):  # noqa: F811
    _git(board.repo, "worktree", "add", "-q", "-b", "wt/card", str(board.tree("card")))
    board.lane("lost", base="main")
    subprocess.run(["rm", "-r", str(board.tree("lost"))], check=True, timeout=20)
    lanes = board.lanes()
    assert lanes["card"]["kind"] == "board" and lanes["lost"]["gone"]
    chat = hub.new_chat("h196-card")
    for answer in (board.attach("card", chat), board.remove("card")):
        assert answer.status_code == 409 and "card of the board" in answer.json()["detail"]
    assert board.remove("lost").status_code == 200 and list(board.lanes()) == ["card"]


def test_a_new_hub_shows_the_lane_and_its_chat_from_what_is_on_the_disk(hub, board):  # noqa: F811
    """Nothing of a lane is kept in memory: a hub that knows only the data folder lists the same."""
    from agents.core import repo_lanes

    chat = hub.new_chat("h196-restart")
    board.lane("kept", base="release", chat="this", session_id=chat)
    hub.orch.checkpoints.create_session_record(chat)

    class Restarted:
        checkpoints, session_id, autonomy_queue = hub.orch.checkpoints, None, hub.orch.autonomy_queue
        get_setting = staticmethod(hub.orch.get_setting)

    [repo] = repo_lanes.detail(Restarted(), board.id)["repos"]
    assert [(lane["name"], [c["id"] for c in lane["chats"]]) for lane in repo["lanes"]] == [("kept", [chat])]


def test_only_the_owner_sees_or_changes_projects(hub, board):  # noqa: F811
    client, base = hub.client, f"/api/projects/{board.id}"
    for headers in (USER, {}):
        assert client.get("/api/projects", headers=headers).status_code in (401, 403)
        assert client.get(base, headers=headers).status_code in (401, 403)
        for path, body in ((f"{base}/lanes", {"name": "x"}), (f"{base}/lanes/x/attach", {}), (f"{base}/lanes/x/remove", {}),
                           (f"{base}/folders", {"path": "/tmp"}), (f"{base}/archive", {}),
                           ("/api/projects", {"name": "x", "folder": "/tmp"})):
            assert client.post(path, headers=headers, json=body).status_code in (401, 403), path
        assert client.patch(base, headers=headers, json={"name": "x"}).status_code in (401, 403)
    # Another page in the owner's browser cannot make one either.
    crossed = client.post(f"{base}/lanes", headers={**OWNER, "Sec-Fetch-Site": "cross-site"}, json={"name": "x"})
    assert crossed.status_code == 403 and not board.tree("x").exists()
    for body in ({"name": "../x"}, {"name": "x", "chat": "this"}, {"name": "x", "session_id": "s"}, {"name": "x", "extra": 1}, {}):
        assert client.post(f"{base}/lanes", headers=OWNER, json=body).status_code == 422
