"""A real hub, a vault with a private note, and a model on loopback, for the trial that the note's text
stays on the map (SW-04).

``python private_vault_hub.py PORT`` makes one installation (tests/support/rehearsal_hub.py: a clone of
this checkout as it is on disk, on a named throwaway profile) and an Obsidian folder, both in one
temporary folder. The same folder is the assistant's vault, so the assistant may read the ordinary
notes and has to leave out the private one by itself. File logging is on before the hub first starts.
It then does what the lines of its standard input say, one JSON answer for each:

* ``start``: the hub on 127.0.0.1:PORT; the answer has the folder, what the notes hold and the token;
* ``relink``: the link in the private note's file points to another note;
* ``seen``: what left, or tried to leave, this machine;
* ``find FILE...`` (a JSON list): every place that has the text of either note, by who holds it: the
  requests the model got, the hub's log and console, and each FILE, which the browser saved or the
  hub wrote (a sealed backup is opened first);
* ``stop``: the hub ends as a service manager ends it, and everything it left on disk is searched.

The model repeats every note's text it is given, so text that reaches it also reaches the chat.
When its input closes, also because the spec was killed, the hub ends and all of it is removed.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

from tests.support.fake_openai_server import FakeOpenAIServer  # noqa: E402
from tests.support.marker_search import LENGTH, find, new_marker, unreadable  # noqa: E402
from tests.support.rehearsal_hub import RehearsalHub, free_port, rehearsal  # noqa: E402

SECONDS = 540.0   # for all of it; the spec's own limit is shorter
NOT_A_KEY = "synthetic-value-for-the-trial-0000000000"   # with one, the hub could try a cloud model
#: The hub's own program opens its backup, with the key file it made in the trial's home folder.
OPEN_BACKUP = """
import shutil, sys
from pathlib import Path
from agents.core.backup import _readable_archive
with _readable_archive(Path(sys.argv[1]), None) as plain:
    shutil.copy(plain, sys.argv[2])
"""
NOTE_TEXT = re.compile(rf"the word ([a-z]{{{LENGTH}}})")


class Model(FakeOpenAIServer):
    def reply(self, system: str, prompt: str) -> str:
        words = list(dict.fromkeys(NOTE_TEXT.findall(f"{system}\n{prompt}")))
        return "The notes have " + " and ".join(f"the word {word}" for word in words) if words else "No note has it."


class Vault:
    """``Garden.md`` and ``Travel.md`` are ordinary notes, ``Diary/Plan.md`` is private and links to one of them."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.ordinary, self.private = new_marker(), new_marker()
        (folder / ".obsidian").mkdir(parents=True)
        (folder / "Diary").mkdir()
        self._write("Garden.md", f"# Garden\n\nThe garden plan has the word {self.ordinary}.\n")
        self._write("Travel.md", "# Travel\n\nTrains and boats.\n")
        self.link("Garden")

    def _write(self, name: str, text: str) -> None:
        (self.folder / name).write_text(text, encoding="utf-8", newline="\n")

    def link(self, note: str) -> None:
        self._write("Diary/Plan.md", f"---\nprivacy: private\ntags: [plan, diary]\n---\n# Plan\n\n"
                    f"{self.private}\n\nThe private plan has the word {self.private}. See [[{note}|{self.private}]].\n")


def main() -> None:
    port = int(sys.argv[1])
    if not 1024 < port < 65536 or port == 8080:
        raise SystemExit("choose a separate loopback test port")
    with tempfile.TemporaryDirectory(prefix="nerva-sw04-", ignore_cleanup_errors=True) as made:
        folder = Path(made).resolve()   # the map refuses a folder behind a link
        temporary = folder / "temporary"
        temporary.mkdir()
        os.environ.update(dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(temporary)))
        vault = Vault(folder / "Notes")
        with Model(port=free_port()) as model, rehearsal(folder, model=model, seconds=SECONDS) as hub:
            with (hub.data / ".env").open("a", encoding="utf-8") as env:
                env.write(f"GEMINI_API_KEY={NOT_A_KEY}\nANTHROPIC_API_KEY={NOT_A_KEY}\n"
                          f"NERVA_OS_VAULT_PATH={vault.folder}\nNERVA_OS_REPOSITORY_DOCS=0\n")
            for setting, value in (("log_to_file", "on"), ("log_level", "DEBUG")):
                done = hub.run("-m", "agents.cli.nerva", "config", "set", f"system.{setting}", value)
                assert done.returncode == 0, done.stdout + done.stderr
            serve(hub, model, vault, port)


def serve(hub: RehearsalHub, model: Model, vault: Vault, port: int) -> None:
    asked, opened = vault.folder.parent / "model-requests.json", vault.folder.parent / "backup.tar.gz"

    def holders(files: dict[str, list[Path]], leave_out: tuple[Path, ...] = ()) -> dict:
        """Who has the text of the ordinary note (that the search works) and of the private one."""
        return {who: {"ordinary": find(vault.ordinary, *places, leave_out=leave_out),
                      "private": find(vault.private, *places, leave_out=leave_out)} for who, places in files.items()}

    def readable(file: str) -> Path:
        if not file.endswith(".tar.gz.enc"):
            return Path(file)
        done = hub.run("-c", OPEN_BACKUP, file, str(opened))
        assert done.returncode == 0, done.stderr
        return opened

    for line in iter(sys.stdin.readline, ""):
        command, _, rest = line.strip().partition(" ")
        match command:
            case "start":
                hub.start(port=port)
                answer = {"token": hub._token, "folder": str(vault.folder), "ordinary": vault.ordinary,
                          "private": vault.private}
            case "relink":
                vault.link("Travel")
                answer = {}
            case "seen":
                answer = {"outgoing": hub.outgoing()}
            case "find":
                asked.write_text(json.dumps(model.requests, default=str), encoding="utf-8")
                answer = holders({"model": [asked], "log": [hub.data / "logs" / "jarvis.log"], "console": [hub.log],
                                  **{file: [readable(file)] for file in json.loads(rest)}})
            case "stop":
                hub.stop()
                for made in (asked, opened):   # by the trial, not by the hub
                    made.unlink(missing_ok=True)
                # The checkout is searched too: an older checkout has saved facts there (agents/data/memory.db).
                left_out = (vault.folder, hub.python.parents[1])
                answer = {"left": holders({"disk": [vault.folder.parent]}, left_out)["disk"],
                          "unreadable": unreadable(vault.folder.parent, leave_out=left_out)}
            case other:
                raise SystemExit(f"not a command of this trial: {other!r}")
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    main()
