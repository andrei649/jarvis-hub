"""Two real editors with ``nerva acp`` as their agent, driven the way a person drives them (H056, H542).

:class:`Neovim` runs CodeCompanion and :class:`Emacs` runs agent-shell, both without a window; each types
into its chat, presses the keys of its own permission prompt and reads its own buffer. The editors are
the ones ``scripts/acp_editor_qualify.py`` fetched into the folder ``ACP_EDITORS`` names.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EDITORS = Path(os.environ["ACP_EDITORS"]) if os.environ.get("ACP_EDITORS") else None
CONFIG = REPO / "tests" / "acp_editors"


class Editor:
    """One running editor. *project* is the folder it was opened in, *home* its own configuration."""

    name = ""

    def __init__(self, hub, project: Path, home: Path, token_file: Path):
        home.mkdir(parents=True, exist_ok=True)
        self._door = Path(tempfile.mkdtemp(prefix="acp"))          # a socket's path has to be short
        self.project, self.home, self.socket = project, home, self._door / "s"
        kept = {name: value for name, value in os.environ.items()
                if not name.upper().startswith(("JARVIS_", "NERVA_"))}
        self.env = {**kept, "HOME": str(home), "XDG_CONFIG_HOME": str(home), "XDG_DATA_HOME": str(home / "data"),
                    "XDG_STATE_HOME": str(home / "state"), "XDG_CACHE_HOME": str(home / "cache"), "TERM": "xterm",
                    "PYTHONUTF8": "1", "JARVIS_HOME": str(home / "nerva"), "NERVA_HUB_URL": hub.url,
                    "NERVA_PYTHON": sys.executable, "NERVA_SCRIPT": str(REPO / "scripts" / "nerva.py"),
                    "NERVA_TOKEN_FILE": str(token_file), "NERVA_PAGE": str(REPO / "docs" / "ACP_EDITORS.md")}
        self.log = (home / "editor.log").open("ab")
        self.process = subprocess.Popen(self.command(), cwd=project, env=self.env, stdin=subprocess.DEVNULL,
                                        stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        self.until(self.socket.exists, "the editor did not start")

    def command(self) -> list[str]:
        raise NotImplementedError

    def screen(self) -> str:
        raise NotImplementedError

    def until(self, check, what: str, seconds: float = 40.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if found := check():
                return found
            assert self.process.poll() is None, f"{self.name} ended: {self.said()}"
            time.sleep(0.05)
        raise AssertionError(f"{self.name}: {what}\n{self.said()}")

    def said(self) -> str:
        log = (self.home / "editor.log").read_text(encoding="utf-8", errors="replace")[-2000:]
        try:
            return f"{log}\n--- screen\n{self.screen()}"
        except Exception as exc:  # noqa: BLE001 - this is only the text of a failure
            return f"{log}\n({exc})"

    def shows(self, text: str, times: int = 1) -> str:
        self.until(lambda: self.screen().count(text) >= times, f"never showed {text!r}")
        return self.screen()

    #: What stands in the chat when the editor asks for permission.
    asking = ""

    def asks(self, about: str) -> str:
        """The permission prompt about *about*; the card of the call itself names the file before that."""
        self.shows(self.asking)
        return self.shows(about)

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.log.close()
        shutil.rmtree(self._door, ignore_errors=True)


class Neovim(Editor):
    name = "Neovim with CodeCompanion"
    asking = "Please select an option"

    def command(self):
        return [str(EDITORS / "nvim/bin/nvim"), "--headless", "--clean", "-u", str(CONFIG / "codecompanion.lua"),
                "--listen", str(self.socket)]

    def _remote(self, *args: str) -> str:
        done = subprocess.run([str(EDITORS / "nvim/bin/nvim"), "--clean", "--server", str(self.socket), *args],
                              env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def lua(self, code: str):
        path = self.home / "ask.lua"
        path.write_text(f"return vim.json.encode({{ (function() {code} end)() }})", encoding="utf-8")
        said = self._remote("--remote-expr", f"luaeval('dofile(_A)', '{path}')")
        rows = json.loads(said)
        return rows[0] if rows else None

    def keys(self, typed: str) -> None:
        self._remote("--remote-send", typed)

    def screen(self) -> str:
        return self.lua("return screen()")

    def open_chat(self) -> str:
        """A new chat; the conversation's id once the agent opened it."""
        self.keys("<Esc>:CodeCompanionChat adapter=nerva<CR>")
        return self.until(self.conversation, "no conversation was opened")

    def conversation(self) -> str | None:
        return self.lua("local c = require('codecompanion').last_chat() "
                        "return c and c.acp_connection and c.acp_connection.session_id or nil")

    def send(self, text: str) -> None:
        self.keys(f"<Esc>Go{text}<Esc><CR>")

    def _press(self, choice: str) -> None:
        self.shows("Please select an option:")
        self.keys(self.lua(f"return require('codecompanion.interactions.chat.tools.labels').keymaps().{choice}"))

    def accept(self) -> None:
        self._press("accept")

    def refuse(self) -> None:
        self._press("reject")

    def choose_mode(self, name: str) -> None:
        """/acp_session_options: the values of the one option, from the editor's own list."""
        self.lua("picks = {} local c = require('codecompanion').last_chat() "
                 "require('codecompanion.interactions.chat.slash_commands.builtin.acp_session_options')"
                 ".new({ Chat = c, config = {} }):execute() return true")
        at = self.until(lambda: self.lua(
            f"for i, p in ipairs(picks) do if tostring(p):find('{name}', 1, true) then return i end end return nil"),
            f"it did not offer {name}")
        self.lua(f"pick({at}) return true")

    def stop(self, *, asked: bool = False) -> None:
        self.keys("<Esc>q")

    def close_chat(self) -> None:
        self.keys("<Esc><C-c>")

    def reopen(self) -> str:
        """The latest earlier conversation of this folder, picked from the editor's own list."""
        self.open_chat()
        self.lua("local c = require('codecompanion').last_chat() "
                 "require('codecompanion.interactions.chat.slash_commands.builtin.resume')"
                 ".new({ Chat = c, config = {} }):execute() return true")
        self.until(lambda: self.lua("return #picks") or 0, "it listed no earlier conversation")
        return self.lua("pick(1) return require('codecompanion').last_chat().acp_connection.session_id")


class Emacs(Editor):
    name = "Emacs with agent-shell"
    asking = "Tool Permission"

    def command(self):
        return ["emacs", "-Q", f"--fg-daemon={self.socket}", "-l", str(CONFIG / "agent_shell.el")]

    def lisp(self, form: str):
        path = self.home / "answer.json"
        done = subprocess.run(["emacsclient", "-s", str(self.socket), "--eval",
                               f'(let ((said {form})) (with-temp-file "{path}" (insert (json-serialize '
                               f'(vector (or said :null))))))'],
                              env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert done.returncode == 0, done.stdout + done.stderr
        return json.loads(path.read_text(encoding="utf-8"))[0]

    def screen(self) -> str:
        return self.lisp("(nerva-screen)")

    def open_chat(self, strategy: str = "new") -> str:
        self.lisp(f'(nerva-open "{self.project}" \'{strategy})')
        return self.until(self.conversation, "no conversation was opened")

    def conversation(self) -> str | None:
        return self.lisp("(nerva-session)")

    def send(self, text: str) -> None:
        self.lisp(f"(progn (nerva-type {json.dumps(text)}) nil)")

    def choose_mode(self, name: str) -> None:
        self.lisp(f'(progn (nerva-press "C-c C-m {name[0]} TAB RET") nil)')

    def steer(self, text: str) -> None:
        self.lisp(f"(progn (nerva-steer {json.dumps(text)}) nil)")

    def accept(self) -> None:
        self.shows("Tool Permission")
        self.lisp('(progn (nerva-press "y") nil)')

    def stop(self, *, asked: bool = False) -> None:
        """agent-shell asks "Interrupt?" first, but not when the key answers an *asked* question."""
        self.lisp(f'(progn (nerva-press "C-c C-c{"" if asked else " y"}") nil)')

    def refuse(self) -> None:
        self.stop(asked=True)

    def close_chat(self) -> None:
        self.lisp("(nerva-close)")

    def reopen(self) -> str:
        """The latest earlier conversation of this folder, as agent-shell itself chooses it."""
        return self.open_chat("latest")
