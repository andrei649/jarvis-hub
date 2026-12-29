"""terminal_sessions.py: the terminals the owner has open in the app (H138, H185).

A terminal here is a folder, a size and what was shown; it is not a shell. Each line the owner submits is one
program, asked for as ``terminal_run`` with ``background_minutes`` asks: the hardline floor, the target's policy,
a card a person accepts, the contract and the kernel. A standing rule, a reviewing model or a grant covers none
of them. ``cd`` and ``clear`` start nothing, so they are answered here and ask nobody.

* **Tied to its card.** The stored request names the terminal and says whether typing was asked for
  (:data:`KEY`), so both stand on the card and are part of what is approved. When it runs, the terminal must
  still be open and wait for this very request; otherwise nothing runs.
* **Typing.** What is typed while a program runs goes to it and is not asked about again, so it is offered
  only where the card said so. A line that names a shell without a script is refused it: what a shell is told are
  commands, and those belong on lines of their own. Any other program that runs commands does as it is told, and the
  card says that too.
* **Kept.** A terminal lives in the hub, not in the page. A page that comes back names the place it had read to
  and gets what follows. One page at a time holds a terminal; the last one that came does.
* **Its end.** After :data:`IDLE_SECONDS` without a page, a waiting line or a program it is gone, and with the hub.
  Programs keep the limits of :mod:`.processes` either way.

What a program wrote is masked before it is kept or shown. The line it has not ended yet is shown at once and
masked as far as it goes; it is replaced once it is whole.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from agents.core.security.store_scrub import scrub_stored_text

from . import pseudo_terminal
from .execution import _MAX_COMMAND_CHARS, LOCAL_HOST_FLAG, parse_argv
from .processes import MAX_MINUTES, ProcessRefused, _end_group

logger = logging.getLogger("jarvis.terminal_sessions")

MAX_SESSIONS = 16
IDLE_SECONDS = 30 * 60
#: How much of what was shown a terminal keeps, and how much of it one frame carries.
KEPT_CHARS = 1_000_000
FRAME_CHARS = 60_000
# In bytes. The terminal of a program drops what a line has beyond 4,095 on Linux, and beyond 1,024 on macOS.
TYPED_CHARS = 1_000 if sys.platform == "darwin" else 4_000
MINUTES = 60
_AGAIN_SECONDS = 2.0
TARGET = "local-host"
#: Where the facts of the terminal stand in the stored request, beside ``args``.
KEY = "owner_terminal"
#: For the page alone, which any other terminal passes over: go on below all that is shown, wherever a program left
#: the cursor.
_BELOW = "\x1b]nerva;below\x07"
_EMPTY = "\x1b[0m\x1b[2J\x1b[3J\x1b[H"
TYPING = ("allowed. What you type while it runs goes to the program and is not asked about again. A program that runs "
          "commands, such as an interpreter or an editor, runs what you type.")
NO_TYPING = "not allowed. Nothing can be typed into the program."

_asking: ContextVar[dict | None] = ContextVar("nerva_owner_terminal", default=None)
_SHELLS = frozenset({"sh", "bash", "dash", "ash", "zsh", "fish", "ksh", "mksh", "csh", "tcsh", "rbash", "busybox", "toybox", "nu",
                     "xonsh", "elvish", "cmd", "powershell", "pwsh", "wsl"})
#: Programs that only start another one.
_AROUND = frozenset({"env", "nice", "nohup", "setsid", "stdbuf", "timeout", "time", "sudo", "doas", "command", "exec", "winpty"})
_OF_A_SHELL = frozenset({"exit", "logout", "export", "unset", "set", "alias", "source", ".", "eval", "history", "jobs", "fg", "bg", "pushd", "popd"})
SAID = {
    "terminal_unknown": "This terminal is not open any more.",
    "terminal_closed": "The terminal this line was typed in is closed, or the hub was started again since. Nothing ran. Type it again in an open one.",
    "terminal_waiting": "The line before this one still waits for your answer.",
    "terminal_busy": "A program runs in this terminal. Stop it, or open another terminal.",
    "terminal_limit": "Too many terminals are open. Close one first.",
    "empty_command": "There is nothing on this line.",
    "command_too_long": f"A line has at most {_MAX_COMMAND_CHARS} characters. Put a longer one into a script.",
    "command_unparseable": "A quote on this line is not closed.",
    "shell_syntax_unsupported": "Pipes, redirections, ;, && and $( ) are read by a shell, and this terminal starts none. "
                                "Run one program on each line, or put them into a script.",
    "shell_for_typing": "A shell would run what you type without asking you. Type each command on a line of its own here instead.",
    "cwd_outside_roots": "That folder is outside the folders the terminal may work in (JARVIS_TERMINAL_LOCAL_ROOTS).",
    "cwd_missing": "There is no such folder.",
    "cd_one_folder": "cd takes one folder. Put quotes around a name with spaces.",
    "nothing_runs": "No program runs here, so nothing was typed into one.",
    "typing_not_approved": "This program was approved without typing. Stop it and submit the line again with typing allowed.",
    "raw_credential_refused": "This holds a key the hub keeps, so it was not passed on.",
    "hardline_denied": "The terminal never runs this command, so it was not passed on to the program.",
    "typing_too_fast": "The program does not read what is typed. Part of it was not passed on.",
    "typing_too_long": f"At most {TYPED_CHARS} characters can be typed at once. One with an accent counts as two or more.",
    "terminal_changed": "The request was changed into one that a terminal does not run. Submit the line again.",
    "executable_not_found": "There is no such program on this computer.",
    "executable_not_permitted": "This file may not be run as a program.",
    "breaker_open": "The hub has stopped a loop and asks for nothing more. Close its breaker under Trust, Loop breaker.",
    "too_many_lines": "Too many lines within a minute. Wait a moment and submit it again.",
    "mode_not_auto": "Commands run only while the approval mode is Auto, and it is not. Change Mode at the top of the page.",
    "kernel_queued": "The approval mode or a rule of this hub changed, and it holds commands back now.",
    "kernel_denied": "The rules of this hub refuse it.",
    "action_kernel_disabled": "The action kernel is off (JARVIS_ACTION_KERNEL), and nothing runs without it.",
    "program_running": "A program still runs in this terminal. Stop it, or leave it running in Background programs?",
}


class TerminalRefused(RuntimeError):
    """``reason`` is one word for a program, the text a sentence for a person."""

    def __init__(self, reason: str, text: str = "") -> None:
        super().__init__(text or SAID.get(reason) or f"The hub refused it ({reason}).")
        self.reason = reason


def _bare_shell(argv: list[str]) -> bool:
    """Whether *argv* names a shell and no script for it: what is typed would be its commands."""
    words = list(argv)
    while words and _program(words[0]) in _AROUND:
        words = words[1:]
        while words and (words[0].startswith("-") or "=" in words[0] or re.fullmatch(r"[\d.]+[smhd]?", words[0])):
            option, words = words[0].startswith("-") and "=" not in words[0], words[1:]
            if option and len(words) > 1 and _program(words[0]) not in _SHELLS | _AROUND and (
                    words[1].startswith("-") or _program(words[1]) in _SHELLS | _AROUND):
                words = words[1:]                                 # what the option is given: env -u NAME sh
    if not words or _program(words[0]) not in _SHELLS:
        return False
    while words and _program(words[0]) in _SHELLS:                # busybox sh
        words = words[1:]
    return not words or words[0].startswith(("-", "+", "/dev/")) or re.fullmatch(r"/[A-Za-z?]", words[0]) is not None


def _program(word: str) -> str:
    return re.split(r"[\\/]", word)[-1].lower().removesuffix(".exe")


def _printable(text: str) -> str:
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


class Session:
    """One terminal. What a program writes arrives in the thread that keeps its output; all else in the hub's loop."""

    def __init__(self, cwd: str, cols: int, rows: int, now: float) -> None:
        self.id = f"term_{secrets.token_hex(4)}"
        self.cwd = self.before = cwd
        self.cols, self.rows = pseudo_terminal.bounded(cols, rows)
        self.line: dict[str, Any] | None = None        # the one that waits or runs
        self.typed = False
        self.terminal: pseudo_terminal.Terminal | None = None
        self.seen_at, self.closed = now, False
        self.page: object | None = None                # the one that holds it
        self.changed: asyncio.Event | None = None      # of that page
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._text, self._dropped, self._pending = "", 0, b""

    # ── what was shown ───────────────────────────────────────────────────

    def hear(self, kept: str, pending: bytes) -> None:
        """What a program wrote: whole lines, masked, and the line it has not ended (:attr:`_Log.sink`)."""
        from agents.core.security.log_redaction import SecretRedactionFilter

        self._add(SecretRedactionFilter().redact_text(kept) if kept else "", pending)

    def _add(self, text: str, pending: bytes) -> None:
        with self._lock:
            self._text, self._pending = self._text + text, pending
            if len(self._text) > KEPT_CHARS:
                cut = self._text.find("\n", len(self._text) - KEPT_CHARS * 3 // 4) + 1 or len(self._text) - KEPT_CHARS // 2
                self._text, self._dropped = self._text[cut:], self._dropped + cut
        self.wake()

    def say(self, text: str) -> None:
        """A line of the hub's own: after what is there, whatever colour that left on."""
        with self._lock:
            fresh = not self._text or self._text.endswith("\n")
        self._add(f"{'' if fresh else chr(10)}{_BELOW}\x1b[0m{text}\x1b[0m\n", b"")

    def clear(self) -> None:
        self._add(_EMPTY, b"")

    def forget(self) -> None:
        """Keep nothing of what was shown; a page that has it is told to drop it."""
        with self._lock:
            self._dropped, self._text = self._dropped + len(self._text), ""
        self.clear()

    def read(self, since: int) -> dict[str, Any]:
        """``{"text", "from", "next", "missed"}``: what follows place *since*, as much as one frame carries."""
        with self._lock:
            begin = min(max(since, self._dropped), self._dropped + len(self._text))
            text = self._text[begin - self._dropped:begin - self._dropped + FRAME_CHARS]
        return {"text": text, "from": begin, "next": begin + len(text), "missed": max(0, begin - since)}

    def unfinished(self) -> str:
        """The line that has no end yet, masked. Nothing while a private key is being written."""
        from agents.core.security.log_redaction import SecretRedactionFilter

        with self._lock:
            pending = self._pending
        if not pending or b"-----BEGIN" in pending:
            return ""
        return SecretRedactionFilter().redact_text(scrub_stored_text(pending.decode("utf-8", "ignore")))

    # ── its page ─────────────────────────────────────────────────────────

    def hold(self, page: object) -> asyncio.Event:
        """*page* holds it from now on. The one before it is woken, and finds that out."""
        self.wake()
        self.page, self.changed, self._loop = page, asyncio.Event(), asyncio.get_running_loop()
        return self.changed

    def wake(self) -> None:
        loop, event = self._loop, self.changed
        if loop is not None and event is not None:
            with contextlib.suppress(RuntimeError):    # the loop has ended
                loop.call_soon_threadsafe(event.set)

    @property
    def state(self) -> str:
        return "idle" if self.line is None else "running" if self.line.get("process_id") else "waiting"

    def view(self) -> dict[str, Any]:
        line = self.line
        shown = None
        if line is not None:
            command = scrub_stored_text(line["command"])
            shown = {**{key: line.get(key) for key in ("task_id", "process_id", "cwd", "minutes", "risk", "pid", "ends_at")},
                     "command": _printable(command), "hidden": command != line["command"], "typed_input": self.typed,
                     "approved": bool(line.get("approved"))}
        terminal = self.terminal
        return {"id": self.id, "state": self.state, "cwd": self.cwd, "cols": self.cols, "rows": self.rows, "line": shown,
                "real": terminal is None or terminal.real, "echo": terminal is None or not self.typed or terminal.echoes()}

    # ── while a program runs ─────────────────────────────────────────────

    def resize(self, cols: int, rows: int) -> None:
        self.cols, self.rows = pseudo_terminal.bounded(cols, rows)
        if self.terminal is not None:
            self.terminal.resize(self.cols, self.rows)

    def write(self, data: bytes) -> None:
        if self.terminal is None or self.state != "running":
            raise TerminalRefused("nothing_runs")
        try:
            self.terminal.write(data)
        except BlockingIOError as full:
            raise TerminalRefused("typing_too_fast") from full
        except (OSError, ValueError) as gone:
            raise TerminalRefused("nothing_runs") from gone

    def over(self, record: Mapping) -> None:
        """Its program ended."""
        self.release()
        self.line, self.typed = None, False
        self.say(f"\x1b[2m{record['said']}")

    def release(self) -> None:
        terminal, self.terminal = self.terminal, None
        if terminal is not None:
            terminal.close()


class Terminals:
    """The open terminals of one hub."""

    def __init__(self, orch: Any, clock: Callable[[], float] = time.monotonic) -> None:
        self._orch, self._clock = orch, clock
        self._sessions: dict[str, Session] = {}
        self._asked_at: deque[float] = deque()
        self._starting: set[asyncio.Task] = set()

    # ── open, find, close ────────────────────────────────────────────────

    @staticmethod
    def unavailable() -> str:
        """Why no terminal can be opened here, or ""."""
        from agents.core.env_config import env_flag
        from agents.core.kernel import kernel_enabled

        off = [name for name, on in (("JARVIS_TERMINAL_TARGETS", env_flag("JARVIS_TERMINAL_TARGETS")),
                                     (LOCAL_HOST_FLAG, env_flag(LOCAL_HOST_FLAG)), ("JARVIS_ACTION_KERNEL", kernel_enabled())) if not on]
        return "" if not off else f"The terminal on this computer is off. Set {', '.join(off)} to 1 and start the hub again."

    @staticmethod
    def _transport(**more: Any) -> Any:
        from .local_transport import LocalHostTransport

        try:
            return LocalHostTransport.from_env(**more)
        except (ValueError, OSError) as exc:
            raise TerminalRefused("local_transport_unavailable", "The folders of the terminal (JARVIS_TERMINAL_LOCAL_ROOTS) cannot be used.") from exc

    def _folder(self, cwd: str | None) -> str:
        found = self._transport().resolve_cwd(cwd)
        if found is None:
            raise TerminalRefused("cwd_outside_roots")
        if not found.is_dir():
            raise TerminalRefused("cwd_missing")
        return str(found)

    def open(self, cwd: str | None = None, cols: int = 80, rows: int = 24) -> Session:
        if why := self.unavailable():
            raise TerminalRefused("terminal_unavailable", why)
        folder = self._folder(cwd)
        self._sweep()
        if len(self._sessions) >= MAX_SESSIONS:
            raise TerminalRefused("terminal_limit")
        session = Session(folder, cols, rows, self._clock())
        self._sessions[session.id] = session
        return session

    def list(self) -> list[Session]:
        self._sweep()
        return list(self._sessions.values())

    def roots(self) -> list[str]:
        return [] if self.unavailable() else list(self._transport().roots)

    def get(self, ident: str) -> Session:
        self._sweep()
        session = self._sessions.get(ident)
        if session is None:
            raise TerminalRefused("terminal_unknown")
        return session

    def _sweep(self) -> None:
        now = self._clock()
        for session in tuple(self._sessions.values()):
            self.look(session)
            if session.page is not None or session.line is not None:
                session.seen_at = now
            elif now - session.seen_at > IDLE_SECONDS:
                self._drop(session)

    def forget(self) -> None:
        """"Forget me": what the open terminals showed goes too. They stay open, with what runs in them."""
        for session in self._sessions.values():
            session.forget()

    def leave(self, session: Session, page: object) -> None:
        if session.page is page:
            session.page, session.seen_at = None, self._clock()

    def _drop(self, session: Session) -> None:
        session.closed = True
        self._sessions.pop(session.id, None)
        session.wake()

    async def close(self, session: Session, running: str = "") -> None:
        """Close it. *running* says what becomes of a program that still runs: ``stop`` or ``leave``."""
        line = session.line
        if session.state == "running":
            if running not in ("stop", "leave"):
                raise TerminalRefused("program_running")
            if running == "stop":
                await self.stop(session)
        self._drop(session)
        if line is not None and line.get("task_id") and not line.get("process_id"):
            try:
                await self._orch.autonomy.apply_decision(line["task_id"], "reject", decided_by="admin", reason="its terminal was closed")
            except Exception:              # answered meanwhile; what runs looks for its terminal and finds none
                logger.info("the request of a closed terminal was answered already", exc_info=True)

    async def stop(self, session: Session) -> None:
        if session.state != "running":
            raise TerminalRefused("nothing_runs")
        await self._orch.processes.stop(session.line["process_id"], by="owner")

    # ── a line ───────────────────────────────────────────────────────────

    async def submit(self, session: Session, text: str, *, typed: bool = False, minutes: int = MINUTES) -> None:
        """Answer ``cd`` and ``clear``; ask for the program of any other line. Raises why it cannot be asked for."""
        self.look(session)
        if session.line is not None:
            raise TerminalRefused("terminal_busy" if session.state == "running" else "terminal_waiting")
        if len(text) > _MAX_COMMAND_CHARS:
            raise TerminalRefused("command_too_long")
        argv, reason = parse_argv(text)
        if argv is None:
            raise TerminalRefused(reason or "command_unparseable")
        if argv[0] in ("cd", "chdir"):
            self._cd(session, argv[1:])
            return
        if argv in (["clear"], ["cls"]):
            session.clear()
            return
        if argv[0] in _OF_A_SHELL or re.fullmatch(r"\w+=.*", argv[0], re.S):
            raise TerminalRefused("shell_syntax_unsupported", f"{_printable(argv[0])[:80]} is read by a shell, and this terminal starts none. "
                                                              "To set a variable for one program: env NAME=value program.")
        if typed and _bare_shell(argv):
            raise TerminalRefused("shell_for_typing")
        await self._ask(session, text.strip(), self._folder(session.cwd), typed, max(1, min(int(minutes), MAX_MINUTES)))

    def _cd(self, session: Session, words: list[str]) -> None:
        if len(words) > 1:
            raise TerminalRefused("cd_one_folder")
        to = words[0] if words else ""
        folder = self._folder(None if not to or to == "~" else session.before if to == "-" else os.path.join(session.cwd, os.path.expanduser(to)))
        self._typed_line(session, f"cd {to}" if to else "cd")
        session.before, session.cwd = session.cwd, folder
        session.wake()

    @staticmethod
    def _typed_line(session: Session, command: str) -> None:
        session.say(f"\x1b[1m{_printable(Path(session.cwd).name or session.cwd)}\x1b[0m $ {_printable(scrub_stored_text(command))}")

    async def _ask(self, session: Session, command: str, cwd: str, typed: bool, minutes: int) -> None:
        from agents.core.approval_outcomes import owners_own_request
        from agents.core.autonomy.terminal_risk import classify

        server = getattr(self._orch, "tool_rpc", None)
        if not callable(getattr(server, "handle", None)):
            raise TerminalRefused("terminal_unavailable", "The terminal is not available on this hub.")
        if str(self._orch.autonomy.policy.effective_mode("jarvis")) != "auto":
            raise TerminalRefused("mode_not_auto")     # the kernel would not let it run, whoever says yes
        self._not_too_many()
        session.line = {"command": command, "cwd": cwd, "minutes": minutes}
        session.typed = typed
        token = _asking.set({"terminal": session.id, "typing": TYPING if typed else NO_TYPING})
        task_id = None
        try:
            with owners_own_request(), counted():
                answer = await server.handle({"tool": "terminal_run", "args": {
                    "target": TARGET, "command": command, "cwd": cwd, "background_minutes": minutes}}, actor="jarvis")
            answer = answer if isinstance(answer, dict) else {}
            if answer.get("reason") == "approval_required" and type(answer.get("task_id")) is int:
                task_id = answer["task_id"]
                session.line = {**session.line, "task_id": task_id, "risk": classify(command)["summary"]}
        finally:
            _asking.reset(token)
            if task_id is None:
                session.line, session.typed = None, False
        if task_id is None:
            reason = str(answer.get("reason") or "refused")
            raise TerminalRefused(reason, str(answer.get("detail") or ""))
        self._typed_line(session, command)

    def _not_too_many(self) -> None:
        """Say it here and in words, before the kernel's breaker counts the line (:func:`counted`)."""
        breaker, now = getattr(self._orch, "loop_detector", None), self._clock()
        if breaker is None:
            return
        if breaker.tripped:
            raise TerminalRefused("breaker_open")
        while self._asked_at and now - self._asked_at[0] >= breaker.window_seconds:
            self._asked_at.popleft()
        if len(self._asked_at) >= breaker.max_repeats:
            raise TerminalRefused("too_many_lines")
        self._asked_at.append(now)

    def look(self, session: Session) -> None:
        """Whether the line that waits still does: it may have been refused, or have run out of time, anywhere."""
        line = session.line
        if line is None or line.get("process_id") or not line.get("task_id"):
            return
        task = self._orch.autonomy_queue.get(line["task_id"])
        if task is not None and not self._as_asked_now(session, task.payload):
            session.line, session.typed = None, False
            session.say("\x1b[33mThis request was changed in Approvals and no longer belongs to this terminal.")
            return
        status = str(getattr(task, "status", "") or "gone")
        line["approved"] = status in ("approved", "running")
        if status == "approved" and session.page is not None:
            self._start_now(line)
        if status in ("proposed", "blocked", "deferred", "approved", "running"):
            return
        self._ended(session, {"rejected": "You did not approve it.", "expired": "Nobody answered in time."}.get(
            status, "The request ended without an answer." if status == "gone" else f"The request ended ({status})."))

    @staticmethod
    def _as_asked_now(session: Session, payload: Any) -> bool:
        """Show the waiting line as its request stands: it may have been changed in Approvals, and a yes given here
        is a yes to that. False when it was taken from this terminal."""
        from agents.core.autonomy.terminal_risk import classify

        facts = payload.get(KEY) if isinstance(payload, Mapping) else None
        if not isinstance(facts, Mapping) or facts.get("terminal") != session.id:
            return False
        args, line = payload.get("args"), session.line or {}
        args = args if isinstance(args, Mapping) else {}
        session.typed = facts.get("typing") == TYPING
        if args.get("command") != line.get("command"):
            line.update(command=str(args.get("command") or ""), risk=classify(str(args.get("command") or ""))["summary"])
        line.update(cwd=args.get("cwd") or session.cwd, minutes=args.get("background_minutes"))
        return True

    def _start_now(self, line: dict[str, Any]) -> None:
        """Its yes was given, and somebody looks at the terminal: run it now, not at the worker's next round, which
        may be a minute away. Stopped agents still hold it, so it is asked for again until it runs."""
        now = self._clock()
        if now - line.get("pushed", -_AGAIN_SECONDS) < _AGAIN_SECONDS:
            return
        line["pushed"] = now

        async def run() -> None:
            try:
                await self._orch.autonomy.tick(limit=1, task_id=line["task_id"])
            except Exception:
                logger.warning("an approved line of a terminal did not start; the worker takes it up", exc_info=True)

        work = asyncio.create_task(run(), name=f"approved line {line['task_id']}")
        self._starting.add(work)
        work.add_done_callback(self._starting.discard)

    @staticmethod
    def _ended(session: Session, why: str) -> None:
        session.line, session.typed = None, False
        session.release()
        session.say(f"\x1b[33m{why.rstrip()}{'' if why.rstrip().endswith('Nothing ran.') else ' Nothing ran.'}")

    # ── what is typed ────────────────────────────────────────────────────

    def type(self, session: Session, text: str) -> None:
        from .terminal_contract import hardline_match

        if session.state != "running":
            raise TerminalRefused("nothing_runs")
        if not session.typed:
            raise TerminalRefused("typing_not_approved")
        if len(text.encode("utf-8", "replace")) > TYPED_CHARS:
            raise TerminalRefused("typing_too_long")
        boundary = getattr(self._orch, "credential_boundary", None)
        if boundary is not None and boundary.holds_known_value(text):
            raise TerminalRefused("raw_credential_refused")
        if text.strip() and hardline_match(text) is not None:
            raise TerminalRefused("hardline_denied")
        session.write(text.encode("utf-8", "replace"))
        if session.terminal is not None and not session.terminal.real:     # no terminal shows what is typed
            session.hear(scrub_stored_text(text.replace("\r", "\n")), b"")

    async def interrupt(self, session: Session) -> None:
        """Ctrl+C. Where the program has no terminal, it is stopped."""
        if session.terminal is not None and session.terminal.real:
            session.write(b"\x03")
        else:
            await self.stop(session)

    # ── its approved program ─────────────────────────────────────────────

    def run_of(self, task: Any) -> Run | None:
        """How the approved *task* is to run when it was asked for in a terminal; None for any other. Raises when
        that terminal is not there, or waits for something else."""
        payload = getattr(task, "payload", None)
        if not isinstance(payload, Mapping) or KEY not in payload:
            return None
        facts = payload[KEY]
        session = self._sessions.get(facts.get("terminal")) if isinstance(facts, Mapping) else None
        if session is None or session.line is None or session.line.get("task_id") != task.id or session.line.get("starts"):
            raise TerminalRefused("terminal_closed")
        self._as_asked_now(session, payload)           # what was approved, should it have been changed on its card
        args = payload["args"] if isinstance(payload.get("args"), Mapping) else {}
        why = "terminal_changed" if args.get("target") != TARGET or args.get("background_minutes") is None else (
            "shell_for_typing" if session.typed and _bare_shell(parse_argv(session.line["command"])[0] or []) else "")
        if why:
            self._ended(session, SAID[why])
            raise TerminalRefused(why)
        session.line = {**session.line, "starts": True}
        return Run(self, session)


class Run:
    """One approved line on its way: what the runner is given to start it with, and what is done with the answer.

    ``transport`` starts it with a terminal around it; as ``processes`` it is what keeps the program."""

    def __init__(self, terminals: Terminals, session: Session) -> None:
        self._session, self._held = session, terminals._orch.processes
        try:
            self.transport = terminals._transport(spawn=pseudo_terminal.spawner(
                session.cols, session.rows, typed=session.typed, opened=self._opened))
        except TerminalRefused as refused:
            terminals._ended(session, str(refused))
            raise

    def _opened(self, terminal: pseudo_terminal.Terminal) -> None:
        self._session.terminal = terminal

    def room(self, port: int | None = None) -> None:
        if self._session.closed:                       # while the kernel was asked
            raise ProcessRefused("terminal_closed", SAID["terminal_closed"])
        self._held.room(port)

    async def adopt(self, proc: Any, **more: Any) -> dict:
        session = self._session
        if session.closed:                             # while it was started
            await _end_group(proc, 0)
            raise ProcessRefused("terminal_closed", SAID["terminal_closed"])
        record = await self._held.adopt(proc, **more, sink=session.hear)
        session.line = {**session.line, "process_id": record["id"], "pid": record["pid"], "ends_at": record["ends_at"]}
        self._held.when_ended(record["id"], session.over)
        session.resize(session.cols, session.rows)     # it may have changed since the start was prepared
        session.wake()
        return record

    def finish(self, answer: Mapping | None) -> None:
        """What the runner said. A program that did not start leaves the terminal free for the next line."""
        if self._session.line is None or self._session.line.get("process_id"):
            return
        answer = answer if isinstance(answer, Mapping) else {}
        reason = str(answer.get("reason") or "it could not be started").partition(":")[0]
        Terminals._ended(self._session, str(answer.get("detail") or SAID.get(reason) or f"The hub refused it ({reason})."))


def counted() -> AbstractContextManager[None]:
    """Count the lines of terminals by themselves: somebody who types quickly is no runaway loop, which would
    stop the work of the whole hub."""
    from agents.core.kernel.budget import one_caller

    return one_caller("owner-terminal")


def request_facts() -> dict[str, Any]:
    """What the hub adds to the stored request of a line: ``{"owner_terminal": {...}}``, or nothing."""
    facts = _asking.get()
    return {} if facts is None else {KEY: dict(facts)}


def card_facts(payload: object) -> tuple[str, str] | None:
    """``(terminal, whether typing is allowed)`` that a card names for a line of a terminal, or None."""
    facts = payload.get(KEY) if isinstance(payload, Mapping) else None
    if not isinstance(facts, Mapping):
        return None
    return str(facts.get("terminal") or "")[:40], TYPING if facts.get("typing") == TYPING else NO_TYPING


def of(orch: Any) -> Terminals:
    """The terminals of this hub. They stand with its programs, because their lines are such."""
    held = getattr(orch, "processes", None)
    if held is None:
        raise TerminalRefused("terminal_unavailable", "The terminal is not available on this hub.")
    if held.terminals is None:
        held.terminals = Terminals(orch)
    return held.terminals


__all__ = ["IDLE_SECONDS", "KEPT_CHARS", "KEY", "MAX_SESSIONS", "NO_TYPING", "SAID", "TYPING", "Run", "Session",
           "TerminalRefused", "Terminals", "card_facts", "counted", "of", "request_facts"]
