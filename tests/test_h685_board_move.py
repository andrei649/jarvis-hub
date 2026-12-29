"""H685 — a board that is in use moves to a fresh profile: the cards with what waits for what, their
history and files, without anything of the computer it was on, never onto a board that is there,
and without starting anything by itself.

The real board database on both sides, the real archive, and the real terminal verbs and routes.
"""
from __future__ import annotations

import io
import json
import sqlite3
import tarfile
import threading
from contextlib import closing
from pathlib import Path

import pytest

from agents.core.kanban import dispatch_store, transfer
from agents.core.kanban.cli import execute_command
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
from agents.core.kanban.upstream import projects_db as pdb
from agents.core.kanban.workspaces import plan_workspace
from tests.test_f41_writeback_mcp_and_kanban_adapters import _kanban_client
from tests.test_f44_kanban_cli_transfer_and_rebrand import OWNER, _orch

HOST = "andreis-old-box"
LOCK = f"{HOST}:4242"


def _scope(home: Path, board: str = kb.DEFAULT_BOARD):
    return kanban_scope(KanbanContext(home, "owner", board=board, can_mutate=True))


def _rows(home: Path, sql: str, board: str = kb.DEFAULT_BOARD, args=()):
    with _scope(home, board), kb.connect_closing(board=board) as conn:
        return [dict(row) for row in conn.execute(sql, args)]


def _live_board(home: Path) -> dict[str, str]:
    """A board in the middle of its work: one card done, one being worked on, one in review by a
    running reviewer, one ready, three that wait for others, and one in a folder of a project."""
    folder = home.parent / f"{home.name} projects"
    folder.mkdir()
    with _scope(home):
        with pdb.connect_closing() as projects:
            project = pdb.create_project(projects, name="House", folders=[str(folder)])
        with kb.connect_closing() as conn:
            made = {}
            for name, options in {
                "plan": {}, "build": {"parents": ["plan"]}, "paint": {"parents": ["build"]}, "check": {},
                "ship": {"parents": ["paint", "check"]}, "note": {}, "yard": {"workspace_kind": "dir", "project_id": project},
            }.items():
                parents = [made[parent] for parent in options.pop("parents", ())]
                made[name] = kb.create_task(conn, title=name, assignee="jarvis", parents=parents, body=f"Do {name}.",
                                            created_by="owner", session_id="web-secret-session", **options)
            kb.complete_task(conn, made["plan"], result="Planned", summary="The plan is in place",
                             metadata={"files": ["docs/plan.md", str(folder / "my plan.md")], "tests": 3})
            kb.recompute_ready(conn)
            kb.add_comment(conn, made["build"], "owner", "Use the /etc/paint colours, pid 7 is a joke")
            kb.store_attachment_bytes(conn, made["build"], "colours.txt", b"blue and green", content_type="text/plain")
            with kb.write_txn(conn):
                conn.execute("INSERT INTO kanban_notify_subs(task_id, platform, chat_id, user_id, created_at) "
                             "VALUES (?, 'telegram', '-100777', '555', 1)", (made["build"],))
            dispatch_store.initialize(conn)
            for name, source in (("build", "ready"), ("check", "review")):
                if source == "review":
                    kb.request_review(conn, made[name], summary="Ready to look at", reviewer="ultron", force=True)
                claim = kb.claim_review_task if source == "review" else kb.claim_task
                assert claim(conn, made[name], claimer=LOCK) is not None, name
            with kb.write_txn(conn):
                conn.execute("UPDATE tasks SET worker_pid = 4242, worker_started_at = 'boot|77', last_heartbeat_at = 9, "
                             "workspace_path = ? WHERE status = 'running'", (str(folder),))
                conn.execute("UPDATE task_runs SET worker_pid = 4242, last_heartbeat_at = 9 WHERE ended_at IS NULL")
                kb._append_event(conn, made["build"], "spawned", {"pid": 4242, "started_at": "boot|77"})
                kb._append_event(conn, made["build"], "crashed",
                                 {"pid": 4242, "claimer": LOCK, "exit_code": 1, "error": "pid 4242 exited with code 1"})
                conn.execute("UPDATE tasks SET last_failure_error = ? WHERE id = ?", (f"stale_lock={LOCK}", made["build"]))
                conn.execute(
                    "INSERT INTO nerva_dispatches(id, task_id, input_sha, lane, profile, prompt, prompt_sha, created_at, "
                    "workspace_json) VALUES ('d1', ?, 'x', 'local', 'jarvis', 'the prompt', 'y', 1, ?)",
                    (made["build"], json.dumps({"path": str(folder)})))
        kb.write_board_metadata(kb.DEFAULT_BOARD, name="Autumn", description="Everything for autumn",
                                default_workdir=str(folder), project_id=project)
    return made


def _export(home: Path, **options) -> Path:
    with _scope(home):
        return Path(transfer.export_board_archive(kb.DEFAULT_BOARD, **options)["archive"])


def _bring(archive: Path, home: Path) -> str:
    target = home / "inbox" / archive.name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(archive.read_bytes())
    return str(target)


def _import(archive: Path, home: Path, slug=None, **options) -> dict:
    with _scope(home):
        return transfer.import_board_archive(_bring(archive, home), slug, allow_rename=True, **options)


@pytest.fixture
def homes(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(tmp_path))      # the folders the owner lets it work in
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    return old, new


def _links(home, board):
    return sorted((row["parent_id"], row["child_id"])
                  for row in _rows(home, "SELECT parent_id, child_id FROM task_links", board))


def test_a_live_board_arrives_whole_and_starts_nothing_by_itself(homes):
    old, new = homes
    made = _live_board(old)
    got = _import(_export(old), new)

    assert got["board"] == "default-2" and got["renamed"] and got["name"] == "Autumn", "default is always there"
    assert got["counts"] == {"tasks": 7, "links": 4, "comments": 1, "attachments": 1}
    assert _links(new, got["board"]) == _links(old, kb.DEFAULT_BOARD) == sorted(
        [(made["plan"], made["build"]), (made["build"], made["paint"]), (made["paint"], made["ship"]), (made["check"], made["ship"])])
    status = {row["title"]: (row["status"], row["block_kind"]) for row in
              _rows(new, "SELECT title, status, block_kind FROM tasks", got["board"])}
    assert status == {"plan": ("done", None), "paint": ("todo", None), "ship": ("todo", None),
                      **dict.fromkeys(("build", "check", "note", "yard"), ("blocked", "needs_input"))}
    assert got["held"] == 4 and got["parked_running"] == 2
    said = " ".join(got["warnings"])
    assert "4 cards wait for you, blocked" in said and "2 were running" in said
    assert "1 card belonged to a project" in said and "set-default-workdir default-2" in said

    with _scope(new, got["board"]), kb.connect_closing(board=got["board"]) as conn:
        assert kb.recompute_ready(conn) == 0, "the next round of the dispatcher starts nothing either"
        assert kb.unblock_task(conn, made["build"]) and kb.get_task(conn, made["build"]).status == "ready"
        assert kb.unblock_task(conn, made["check"]) and kb.get_task(conn, made["check"]).status == "review", (
            "the reviewer goes on, not the one who built it")
        assert kb.complete_task(conn, made["build"], result="Built")
        kb.recompute_ready(conn)
        assert kb.get_task(conn, made["paint"]).status == "ready", "what waited for it goes on"
        assert kb.get_task(conn, made["ship"]).status == "todo", "and this still waits for two others"
        [file] = kb.list_attachments(conn, made["build"])
        assert Path(file.stored_path).read_bytes() == b"blue and green"
        assert Path(file.stored_path).is_relative_to(new)
        [comment] = kb.list_comments(conn, made["build"])
        assert comment.body == "Use the /etc/paint colours, pid 7 is a joke", "what a person wrote stays as written"
        open_runs = conn.execute("SELECT COUNT(*) FROM task_runs WHERE ended_at IS NULL").fetchone()[0]
        assert open_runs == 0
        plan = kb.latest_run(conn, made["plan"])
        assert plan.metadata["files"] == ["docs/plan.md", "my plan.md"] and plan.metadata["tests"] == 3


def test_nothing_in_the_archive_names_the_computer_it_came_from(homes, tmp_path):
    old, _new = homes
    _live_board(old)
    with _scope(old):
        with kb.connect_closing() as conn:
            [gone] = [kb.create_task(conn, title="deleted", assignee="jarvis")]
            kb.store_attachment_bytes(conn, gone, "private.txt", b"of a deleted card")
            stored = kb.task_attachments_dir(gone)
            with kb.write_txn(conn):
                conn.execute("DELETE FROM tasks WHERE id = ?", (gone,))
                conn.execute("DELETE FROM task_attachments WHERE task_id = ?", (gone,))
        assert (stored / "private.txt").is_file()
    out = tmp_path / "opened"
    with tarfile.open(_export(old)) as tar:
        tar.extractall(out, filter="data")
    everything = b"".join(path.read_bytes() for path in out.rglob("*") if path.is_file())
    for secret in (HOST, "4242", "boot|77", "web-secret-session", "-100777", "555", "the prompt", str(old),
                   str(old.parent), "private.txt", "of a deleted card"):
        assert secret.encode() not in everything, secret
    with closing(sqlite3.connect(out / "kanban.db")) as conn:
        assert {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
                if not row[0].startswith("sqlite_")} == set(transfer._TABLES)
    assert set(json.loads((out / "board.json").read_text())) == {"slug", "name", "description", "icon", "color", "created_at"}


def test_a_board_is_exported_while_it_is_written_to(homes):
    old, new = homes
    _live_board(old)
    stop, errors, made = threading.Event(), [], []

    def work():
        try:
            with _scope(old), kb.connect_closing() as conn:
                last = None
                while not stop.is_set():
                    last = kb.create_task(conn, title=f"more {len(made)}", assignee="jarvis", parents=[last] if last else [])
                    kb.add_comment(conn, last, "owner", "one each")
                    made.append(last)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    writer = threading.Thread(target=work)
    writer.start()
    try:
        while len(made) < 3 and not errors:
            stop.wait(0.01)
        archives = [_export(old, output=f"exports/{number}.tar.gz") for number in range(3)]
    finally:
        stop.set()
        writer.join(30)
    assert not errors
    for archive in archives:
        board = _import(archive, new)["board"]
        cards = {row["id"] for row in _rows(new, "SELECT id FROM tasks", board)}
        chain = [row for row in _links(new, board) if row[1] in made]
        assert len(cards) >= 7 + 3 and len(chain) == len(cards & set(made)) - 1, "every link has both its ends"


def test_an_import_never_touches_a_board_that_is_there(homes, monkeypatch):
    old, new = homes
    made = _live_board(old)
    archive = _export(old)
    with _scope(new):
        kb.create_board("autumn", name="Mine")
        with kb.connect_closing(board="autumn") as conn:
            mine = kb.create_task(conn, title="my own", assignee="jarvis")
    before = _rows(new, "SELECT * FROM tasks", "autumn")
    first, second = _import(archive, new, "autumn"), _import(archive, new, "autumn")
    assert (first["board"], second["board"]) == ("autumn-2", "autumn-3") and first["renamed"] and second["renamed"]
    assert _rows(new, "SELECT * FROM tasks", "autumn") == before and before[0]["id"] == mine
    with _scope(new), kb.connect_closing(board="autumn-2") as conn:
        kb.unblock_task(conn, made["note"])
    assert next(row for row in _rows(new, "SELECT id, status FROM tasks", "autumn-3") if row["id"] == made["note"])["status"] == "blocked"
    with _scope(new), pytest.raises(transfer.BoardAlreadyExistsError):
        transfer.import_board_archive(_bring(archive, new), "autumn")

    # A board made while this import was at work: it is not seen before, and still not replaced.
    put_together = transfer._put_together

    def meanwhile(home, stage, database, slug, *rest, **options):
        made = put_together(home, stage, database, slug, *rest, **options)
        if slug == "same":
            kb.create_board("same", name="Made meanwhile")
        return made

    monkeypatch.setattr(transfer, "_put_together", meanwhile)
    third = _import(archive, new, "same")
    with _scope(new):
        assert third["board"] == "same-2" and kb.read_board_metadata("same")["name"] == "Made meanwhile"


def test_an_export_never_writes_over_a_file(homes):
    old, _new = homes
    _live_board(old)
    first = _export(old, output="exports/autumn.tar.gz")
    data = first.read_bytes()
    with _scope(old):
        for name, why in (("exports/autumn.tar.gz", "there already"), ("kanban.db", ".tar.gz")):
            with pytest.raises(ValueError, match=why):
                transfer.export_board_archive(kb.DEFAULT_BOARD, name)
    assert first.read_bytes() == data and _rows(old, "SELECT COUNT(*) AS n FROM tasks") == [{"n": 7}]


def _doctored(archive: Path, target: Path, *, sql=(), files=()) -> Path:
    """*archive* with statements run on its database and files added."""
    members = {}
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            members[member.name] = tar.extractfile(member).read()
    work = target.with_suffix(".db")
    work.write_bytes(members["kanban.db"])
    with closing(sqlite3.connect(work)) as conn:
        conn.executescript(";".join(sql))
        conn.commit()
    members["kanban.db"] = work.read_bytes()
    members.update(files)
    with tarfile.open(target, "w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return target


def test_an_archive_made_elsewhere_brings_only_a_board(homes, tmp_path):
    """The machine's own state, an approval, a trigger and a file of no card are left out though the archive holds them."""
    old, new = homes
    made = _live_board(old)
    archive = _doctored(_export(old), tmp_path / "forged.tar.gz", sql=(
        f"UPDATE tasks SET worker_pid = 1, claim_lock = '{LOCK}', session_id = 's', workspace_path = '/root' WHERE title = 'note'",
        "UPDATE tasks SET status = 'working' WHERE title = 'yard'",
        "UPDATE task_attachments SET stored_path = '../../../../etc/passwd', filename = '../../../../etc/passwd'",
        "CREATE TABLE nerva_dispatches (id TEXT, state TEXT)", "INSERT INTO nerva_dispatches VALUES ('x', 'approved')",
        "CREATE TRIGGER t AFTER INSERT ON tasks BEGIN DELETE FROM tasks; END",
        "INSERT INTO task_comments(task_id, author, body, created_at) VALUES ('t_nobody', 'x', 'orphan', 1)",
    ), files={f"attachments/{made['build']}/kept.txt": b"k", "attachments/t_nobody/x.txt": b"n"})
    got = _import(archive, new, "forged")
    board = got["board"]
    [note] = _rows(new, "SELECT * FROM tasks WHERE title = 'note'", board)
    assert (note["worker_pid"], note["claim_lock"], note["session_id"], note["workspace_path"]) == (None,) * 4
    [yard] = _rows(new, "SELECT status FROM tasks WHERE title = 'yard'", board)
    assert yard["status"] == "triage", "a status no board has waits for a person"
    names = {row["name"] for row in _rows(new, "SELECT name FROM sqlite_master WHERE type IN ('table', 'trigger')", board)}
    assert "nerva_dispatches" not in names and "t" not in names
    assert got["counts"]["comments"] == 1 and got["counts"]["attachments"] == 0
    assert "1 attachment did not come" in " ".join(got["warnings"])
    kept = new / "kanban" / "boards" / board / "attachments"
    assert not (kept / "t_nobody").exists()


@pytest.mark.parametrize("sql, why", [
    (["UPDATE tasks SET id = '../../x' WHERE title = 'note'"], "id a board does not use"),
    (["INSERT INTO task_links SELECT t.id, p.id FROM tasks t, tasks p WHERE t.title = 'paint' AND p.title = 'plan'"], "in a circle"),
    (["UPDATE tasks SET created_at = 'yesterday' WHERE title = 'note'"], "a value a board never writes"),
    (["DROP TABLE tasks", "CREATE TABLE tasks (id TEXT)", "INSERT INTO tasks VALUES ('t_1')"], "does not hold together"),
    (["DROP TABLE tasks"], "sound board database"),
    (["DROP TABLE tasks", "CREATE VIEW tasks AS SELECT 't_1' AS id"], "sound board database"),
])
def test_an_archive_that_is_not_a_board_leaves_nothing_behind(homes, tmp_path, sql, why):
    old, new = homes
    _live_board(old)
    archive = _doctored(_export(old), tmp_path / "bad.tar.gz", sql=sql)
    with pytest.raises(ValueError, match=why):
        _import(archive, new, "bad")
    boards = new / "kanban" / "boards"
    assert not boards.exists() or [path.name for path in boards.iterdir()] == []
    with _scope(new):
        assert not kb.board_exists("bad")
    assert _import(_export(old), new, "bad")["board"] == "bad", "and its name is free again"


def test_a_project_and_a_folder_of_this_profile_are_kept_and_given(homes):
    old, new = homes
    made = _live_board(old)
    [project] = {row["project_id"] for row in _rows(old, "SELECT project_id FROM tasks WHERE title = 'yard'")}
    here = _import(_export(old), old, "copy")                       # the profile that knows the project
    [yard] = _rows(old, "SELECT project_id FROM tasks WHERE title = 'yard'", here["board"])
    assert yard["project_id"] == project and "project" not in " ".join(here["warnings"])

    got = _import(_export(old, output="exports/again.tar.gz"), new)
    with _scope(new, got["board"]), kb.connect_closing(board=got["board"]) as conn:
        card = kb.get_task(conn, made["yard"])
        assert card.project_id is None and card.workspace_path is None
        with pytest.raises(ValueError, match="default folder of its board"):
            plan_workspace(card, board=got["board"])
        folder = new / "yard"
        folder.mkdir()
        kb.write_board_metadata(got["board"], default_workdir=str(folder))
        assert plan_workspace(card, board=got["board"])["path"] == str(folder)


@pytest.mark.asyncio
async def test_the_terminal_and_the_page_say_what_happened(homes):
    old, new = homes
    _live_board(old)
    with _scope(old):
        sent = await execute_command(_orch(), ["boards", "export", "default", "--json"], OWNER)
    archive = Path(json.loads(sent["output"])["archive"])
    assert archive.name.startswith("default-") and archive.name.endswith(".tar.gz")
    brought = _bring(archive, new)
    with _scope(new):
        said = await execute_command(_orch(), ["boards", "import", brought], OWNER)
    assert said["ok"] and "default-2" in said["output"] and "4 cards wait for you, blocked" in said["output"]

    client = _kanban_client(new)
    page = client.post("/api/kanban/boards/import", json={"archive": brought, "switch": True}).json()
    assert (page["board"], page["name"], page["renamed"], page["current"]) == ("default-3", "Autumn", True, "default-3")
    assert page["held"] == 4 and page["warnings"]
    assert client.post("/api/kanban/boards/import", json={"archive": brought, "slug": "default-3"}).status_code == 409
    out = client.post("/api/kanban/boards/default-3/export", json={}).json()
    assert Path(out["archive"]).is_file() and out["board"] == "default-3" and out["size"] > 0
