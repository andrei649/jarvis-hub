"""SW-02: ``nerva backup restore ARCHIVE --exact`` also takes away what was made since the backup, and
nothing that no archive holds, that a restore leaves live, or that is not safe in the rollback point."""
from __future__ import annotations

import io
import os
import sqlite3
import subprocess
import sys
from contextlib import closing, redirect_stdout, suppress
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.cli import nerva
from agents.cli.client import HubUnavailable
from agents.core import backup as bk
from tests.test_h162_backup_transfer import ADMIN, _seed, client, env  # noqa: F401 - fixtures

REPO = Path(__file__).resolve().parents[1]


def put(root: Path, *names: str) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"text of {name}", encoding="utf-8")


def files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*")
            if not p.is_dir() and p.relative_to(root).parts[0] != "backups"}


def restore(env, name: str, *words: str, hub=None):  # noqa: F811
    """The command, with no hub, or with one that gives the answer *hub* to the request."""
    asked = []

    def post(path, body):
        asked.append((path, body))
        if hub is None:
            raise HubUnavailable("http://127.0.0.1:1", "refused")
        return hub

    out, err = io.StringIO(), io.StringIO()
    code = nerva.main(["backup", "restore", name, *words], context=nerva.Context(
        environ={"JARVIS_HOME": str(env.root)}, out=out, err=err, inp=io.StringIO(),
        client_factory=lambda _env: SimpleNamespace(post=post)))
    return SimpleNamespace(code=code, out=out.getvalue(), err=err.getvalue(), asked=asked)


CONFIRM = ("--confirm", "RESTORE")
#: Made after the backup, and gone after an exact restore.
SINCE = ("skills/tidy/SKILL.md", "skills/tidy/references/order.md", "imports/imports.db", "learning/notes.json")
#: Made after the backup too, and there after any restore.
STAYS = (".env", "kill_switch.json", "security/tokens.json", "hooks/hooks.json", "update/trust.json", "ESTOP",
         "subagents/SPAWN_PAUSED", "diary-journal")


@pytest.fixture
def box(env):  # noqa: F811
    """A backup of a profile, and what its owner, an import and a hub made after it."""
    put(env.root, "souls/note.md")
    name = Path(bk.create_backup()["archive"]).name
    (env.root / "souls" / "note.md").write_text("later", encoding="utf-8")
    _seed(env.root / "imports" / "imports.db")
    put(env.root, *(name for name in (*SINCE, *STAYS) if not name.endswith(".db")))
    env.name = name
    return env


def test_without_it_a_restore_keeps_what_was_made_since_and_says_so(box):
    said = restore(box, box.name, *CONFIRM)
    assert said.code == 0 and files(box.root) >= {*SINCE, *STAYS}
    assert "4 file(s) that the backup does not hold are still there: imports/imports.db, " in said.out
    assert "--exact" in said.out and "removed" not in said.out


def test_an_exact_restore_leaves_the_archives_files_and_what_every_restore_keeps(box):
    with closing(sqlite3.connect(box.root / "imports" / "imports.db")) as live:
        live.execute("PRAGMA journal_mode=WAL")
        live.execute("INSERT INTO t DEFAULT VALUES")
        live.commit()
        held = {side: (box.root / "imports" / f"imports.db{side}").read_bytes() for side in ("-wal", "-shm")}
    for side, data in held.items():                       # as a killed process leaves them
        (box.root / "imports" / f"imports.db{side}").write_bytes(data)
    said = restore(box, box.name, "--exact", *CONFIRM)
    assert said.code == 0, said.err
    assert "4 file(s) made since the backup were removed; the rollback point holds them" in said.out
    assert files(box.root) == {"settings.db", "notes.json", "souls/note.md", "backup_manifest.json", *STAYS}
    assert not (box.root / "skills").exists() and not (box.root / "imports").exists()
    assert (box.root / "souls" / "note.md").read_text(encoding="utf-8") == "text of souls/note.md"

    # The rollback point puts them back: nothing was the last copy.
    rollback = bk.last_restore()["rollback"]
    assert restore(box, rollback, *CONFIRM).code == 0 and files(box.root) >= {*SINCE, *STAYS}
    with closing(sqlite3.connect(box.root / "imports" / "imports.db")) as db:
        assert db.execute("SELECT COUNT(*) FROM t").fetchone() == (2,)


def test_a_link_and_a_name_that_may_be_the_same_file_are_left(box):
    outside = box.tmp / "outside.txt"
    outside.write_text("theirs", encoding="utf-8")
    link = box.root / "souls" / "link.md"
    try:
        os.symlink(outside, link)
    except OSError:
        link = None                                       # Windows without the right to make one
    assert restore(box, box.name, "--exact", *CONFIRM).code == 0
    assert outside.read_text(encoding="utf-8") == "theirs" and (link is None or link.is_symlink())
    same = {("souls", "NOTE.md"), ("souls", "caf\u0065\u0301.md")}     # another case, and the accent as its own character
    assert bk._made_since({*same, ("new.md",)}, {("Souls", "note.md"), ("souls", "caf\u00e9.md")}, False) == [("new.md",)]


def test_nothing_is_removed_when_the_rollback_point_does_not_pass_its_check(box, monkeypatch):
    real = bk.create_backup

    def damaged(*args, **kwargs):
        made = real(*args, **kwargs)
        path = Path(made["archive"])
        path.write_bytes(path.read_bytes()[:-40])
        return made

    monkeypatch.setattr(bk, "create_backup", damaged)
    said = restore(box, box.name, "--exact", *CONFIRM)
    assert said.code == 1 and "nothing made since the backup was removed, because the rollback point" in said.out
    assert files(box.root) >= {*SINCE, *STAYS}
    assert "still there" in said.out and "were removed" not in said.out


def test_a_quick_snapshot_is_refused_by_the_command_and_by_the_hub(box, client):  # noqa: F811
    quick = Path(bk.create_backup(quick=True)["archive"]).name
    before = files(box.root)
    said = restore(box, quick, "--exact", *CONFIRM)
    assert said.code == 1 and "needs a full backup" in said.err and files(box.root) == before
    answer = client.post("/api/admin/backup/restore", headers=ADMIN, json={"name": quick, "exact": True})
    assert answer.status_code == 422 and "needs a full backup" in answer.json()["error"]
    assert bk.pending_restore() is None


def odd_names(root: Path) -> None:
    """Files made since whose names a log, a console or a card cannot carry as they are."""
    put(root, "skills/\u0437\u0430\u043c\u0435\u0442\u043a\u0438.md")
    if os.name != "nt":                                   # Windows has no such names
        put(root, "a\x1b[2J\nnothing goes, ACCEPT.md", "/".join(["b" * 200] * 4))
        with suppress(OSError):                           # a byte that is not UTF-8: macOS refuses it
            (root / "a\udce9.md").write_text("x", encoding="utf-8")


def test_a_strange_file_name_neither_stops_the_start_of_the_hub_nor_writes_its_own_lines(env):  # noqa: F811
    import serve

    name = Path(bk.create_backup()["archive"]).name
    odd_names(env.root)
    said = bk.restore_request(name, exact=True)["preview"]["effect"]
    assert "REMOVED, " in said and said.isprintable() and len(said) < 700
    for encoding in ("cp1252", "utf-8"):                  # a log file on Windows, and one elsewhere
        assert bk.stage_restore(name)["ok"]
        log = io.TextIOWrapper(io.BytesIO(), encoding=encoding)
        with redirect_stdout(log):
            done = serve.apply_staged_restore()
        log.flush()
        text = log.buffer.getvalue().decode(encoding)
        assert done["status"] == "restored" and "still there: " in text and len(text.splitlines()) == 2, text


async def test_the_card_says_what_goes_and_an_accept_applies_exactly_that(box, client):  # noqa: F811
    def ask(**body):
        return client.post("/api/admin/backup/restore", headers=ADMIN, json={"name": box.name, **body})

    assert ask(exact="yes").status_code == 400
    plain, exact = ask().json(), ask(exact=True).json()
    assert exact["exact"] is True and "exact" not in plain and exact["pending"] != plain["pending"]
    assert ask(exact=True).json() == {**exact, "existing": True}
    card, other = box.queue.get(exact["pending"]), box.queue.get(plain["pending"])
    assert "and remove every file made since" in card.title and "remove" not in other.title
    effect = card.payload["preview"]["effect"]
    assert "are REMOVED, 4 now: imports/imports.db, " in effect and "and 1 more" in effect
    assert "(and kill_switch.json and .env, where the archive has none) stay as they are now" in card.payload["preview"]["kept"]
    assert "exact" not in other.payload and "are kept" in other.payload["preview"]["effect"]

    assert (await bk.apply_approved(card, box.orch))["status"] == "ok"
    assert files(box.root) >= set(SINCE), "an accept only stages it"
    # What serve.py does before a store opens. A process of its own: this one has the hub's stores open.
    subprocess.run([sys.executable, "-c", "from agents.core import backup; backup.apply_pending_restore()"],
                   cwd=REPO, check=True, timeout=60)
    done = bk.last_restore()
    assert (done["status"], done["ok"], done["removed"], done["stayed"]) == ("restored", True, 4, 0)
    assert not files(box.root) & set(SINCE) and files(box.root) >= set(STAYS)


def test_the_command_passes_it_to_a_running_hub_and_refuses_the_answer_of_one_that_does_not_know_it(box):
    said = restore(box, box.name, "--exact", hub={"pending": 7, "exact": True, "restart": "self"})
    assert said.asked == [("/api/admin/backup/restore", {"name": box.name, "exact": True})]
    assert said.code == 0 and f"exact restore of {box.name} queued" in said.out
    said = restore(box, box.name, "--exact", hub={"pending": 7, "restart": "self"})
    assert said.code == 1 and "Decline approval #7" in said.err
    said = restore(box, box.name, "--exact", "--json", hub={"pending": 7, "restart": "self"})
    assert said.code == 1 and "Decline approval #7" in said.err and '"pending": 7' in said.out
    assert restore(box, box.name, hub={"pending": 8, "restart": "self"}).asked[0][1] == {"name": box.name}
