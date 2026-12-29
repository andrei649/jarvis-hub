"""H626: a restart, a crash and a file change come out the same on Windows itself and in WSL 2.

Each test asks the same on every system. ``.github/workflows/h626-windows-wsl-native.yml`` runs this file on both sides
of one computer and compares the two reports; here it runs like any other test.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess  # nosec B404 - taskkill with a fixed argument list
import time
from pathlib import Path

import pytest

from agents.core.environments.local_transport import LocalHostTransport
from agents.core.file_tools import FileScope, FileTools, SnapshotStore
from agents.core.install_identity import hub_lock_taken
from tests.support import rehearsal_hub
from tests.support.rehearsal_hub import rehearsal
from tests.test_h160_restart_ui import CONFIRM, RESTART

ASKED = "Unde am pus cărțile? \N{BOOKS} țșăîâ"


class KeptHub(rehearsal_hub.RehearsalHub):
    """The hub as ``nerva service install`` runs it on Windows: a keeper starts it again when it ends."""

    def _command(self, port: int) -> list[str]:
        return [str(self.checkout / "scripts" / "service_keeper.py"), "--log", str(self.folder / "kept.log"),
                "--profile", str(self.data), "--port", str(port)]

    def last_lines(self, count: int = 40) -> str:
        log = self.folder / "kept.log"
        return "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-count:]) if log.exists() else ""

    def starts(self) -> int:
        """How often a hub finished its start here. A restart may keep the process, so its number says nothing."""
        return (self.folder / "kept.log").read_text(encoding="utf-8", errors="replace").count("Application startup complete.")

    def after(self, starts: int) -> int:
        """Wait for the start after the first *starts*: the process that answers then."""
        end = time.monotonic() + self._left(90)
        while self.starts() <= starts or not self._ready():
            assert time.monotonic() < end, f"no hub after start {starts}\n{self.last_lines()}"
            time.sleep(0.2)
        assert self.starts() == starts + 1, self.last_lines()
        return self.json("GET", "/api/status/runtime")["pid"]


@pytest.mark.timeout(280)
def test_what_was_said_and_set_is_there_after_a_restart_and_after_a_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(rehearsal_hub, "RehearsalHub", KeptHub)
    with rehearsal(tmp_path, seconds=260) as hub:
        hub.start()
        chat = hub.json("POST", "/chat", {"message": ASKED})["session_id"]
        hub.json("PUT", "/api/admin/settings/ambient", {"values": {"quiet_hours_start": 3, "quiet_hours_end": 4}})

        def is_there():
            said = json.dumps(hub.json("GET", f"/sessions/{chat}/transcript"), ensure_ascii=False)
            assert ASKED in said
            kept = {row["key"]: row["value"] for row in hub.json("GET", "/api/admin/settings/ambient")["ambient"]}
            assert kept["quiet_hours_start"] == 3

        is_there()
        status, answer = hub.request("POST", RESTART, CONFIRM)           # as the button on the page does
        assert status == 202, answer
        pid = hub.after(1)
        is_there()

        if os.name == "nt":                                  # as a crash: nothing of it gets to finish
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, check=True)  # nosec B603 B607
        else:
            os.kill(pid, signal.SIGKILL)
        assert hub.after(2) != pid
        is_there()
        log = (hub.folder / "kept.log").read_text(encoding="utf-8", errors="replace")
        assert "ended with status 75" in log or os.name != "nt"        # elsewhere the hub takes its own place

        hub.kill()                                           # and with its keeper it stays away
        end = time.monotonic() + 15
        while hub_lock_taken(hub.data):
            assert time.monotonic() < end, "a hub is left behind"
            time.sleep(0.1)


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "Dosar cu spații țș"
    root.mkdir()
    return root, FileTools(FileScope([root]), snapshots=SnapshotStore(tmp_path / "kept"))


@pytest.mark.parametrize("before,after", [
    (b"one\r\ntwo\r\n", "one\r\nthree\r\n"), (b"one\ntwo\n", "one\nthree\n"), (b"\xef\xbb\xbfone\r\n", "\ufeffone\r\ntwo"),
    ("țșă \N{BOOKS}\n".encode(), "ăâî\r\nmixed\n"), (b"", "no line end")], ids=["crlf", "lf", "bom", "letters", "empty"])
async def test_a_file_is_written_and_put_back_byte_for_byte(folder, before, after):
    root, tools = folder
    file = root / "Notițe.txt"
    file.write_bytes(before)
    done = await tools.write_file({"path": "Notițe.txt", "content": after}, approved=True)
    assert done["ok"] and file.read_bytes() == after.encode()
    assert (await tools.read_file({"path": str(file)}))["ok"]
    assert tools.restore_snapshot(done["snapshot_ref"]) and file.read_bytes() == before
    gone = await tools.delete_file({"path": "Notițe.txt"}, approved=True)
    assert gone["ok"] and not file.exists()
    assert tools.restore_snapshot(gone["snapshot_ref"]) and file.read_bytes() == before


async def test_a_new_file_far_down_is_made_and_taken_back(folder):
    root, tools = folder
    name = "/".join(["un nume destul de lung"] * 9) + "/ultimul.txt"
    assert len(str(root / name)) > 240
    done = await tools.write_file({"path": name, "content": "x\n"}, approved=True)
    if not done["ok"]:                                       # Windows without long paths: refused, and nothing is left
        assert os.name == "nt" and not (root / name).exists()
        return
    assert (root / name).read_bytes() == b"x\n"
    assert tools.restore_snapshot(done["snapshot_ref"]) and not (root / name).exists()


@pytest.mark.parametrize("path", ["../outside.txt", "sub/../../outside.txt", ".env", "id_rsa"])
async def test_the_same_paths_are_refused(folder, path):
    root, tools = folder
    (root.parent / "outside.txt").write_text("private", encoding="utf-8")
    assert not (await tools.read_file({"path": path}))["ok"]
    assert not (await tools.write_file({"path": path, "content": "x"}, approved=True))["ok"]
    assert (root.parent / "outside.txt").read_text(encoding="utf-8") == "private" and not list(root.iterdir())


async def test_a_program_gets_the_folder_and_the_letters_and_nothing_of_the_keys(folder, monkeypatch):
    import sys

    root, _tools = folder
    monkeypatch.setenv("OPENAI_API_KEY", "sk-not-for-a-program")
    code = "import os, sys; print(os.getcwd()); print(sys.argv[1]); print(os.environ.get('OPENAI_API_KEY'))"
    done = await LocalHostTransport([root]).run([sys.executable, "-c", code, ASKED])
    where, said, key = done["stdout"].splitlines()
    assert Path(where) == root.resolve() and said == ASKED and key == "None"
