"""H224 — `nerva chat -i`: the interactive terminal chat and its keyboard model.

Built on this client's own line editor (``line_editor``; prompt_toolkit is not a dependency of this
repository, and the CLI stays stdlib-only). :data:`OWN_KEYS` is the list of keys, printed by
``/keys``; ``docs/cli-chat-receipts.md`` says what each does. GNU readline (:data:`READLINE_BINDINGS`)
and plain input remain for a terminal that editor cannot draw in, and for
``NERVA_CHAT_EDITOR=readline``. The rules that hold for every key:

Ctrl+C                 clear the draft; on an empty draft while a turn runs, stop
                       that turn (``POST /chat/interrupt``, the caller's own turn
                       only); idle and empty, arm exit — a second Ctrl+C exits
Ctrl+D                 exit (on an empty line, readline's rule)
Enter                  submit
Alt+Enter, Shift+Enter newline in the draft (Shift+Enter where the terminal sends
                       a distinct sequence: kitty/CSI-u ``ESC[13;2u`` or xterm's
                       modifyOtherKeys ``ESC[27;2;13~``); a trailing ``\\`` also
                       continues the message on the next line
Ctrl+X Ctrl+E, /edit   compose in ``$VISUAL``/``$EDITOR`` (owner-only 0600 temp
                       file, removed afterwards); the text comes back as the draft
Ctrl+L                 redraw (clear the screen, keep the draft)
Esc Esc                discard the draft (Ctrl+Y brings it back: it is killed, not lost)
Tab / Shift+Tab        cycle completions: the hub's slash commands and their arguments
                       (``POST /api/commands/complete``, what this credential may
                       run), this client's own commands, and ``@file:`` paths
                       (``GET /api/context-refs``)
Up / Down              history (persistent, owner-only file in the user's config
                       dir; ``--no-history`` or ``NERVA_CHAT_HISTORY=off`` keeps none)
paste                  bracketed paste: a multi-line paste is one draft, not N turns
=====================  ==========================================================
=======
* Ctrl+C clears the draft; on an empty draft while a turn runs it stops that turn
  (``POST /chat/interrupt``, the caller's own turn only); idle and empty it arms the exit, and a
  second one leaves.
* No key approves anything, and none starts a shell command.
* A key that does something beside the draft (the editor, a menu, a picture, the microphone, a
  question of the turn) gives the draft back as it was.
* What was typed but not sent is there again: with Ctrl+Y, with Up, or by itself.

Client commands (never sent to the hub): ``/edit``, ``/image PATH``, ``/paste-image``,
``/switch [N|id|new]`` (your sessions, ``GET /sessions``), ``/model [N|id]`` (the hub's
local models; switching is the owner's admin route and is refused otherwise), ``/skills``
(each of the three without words opens a list to choose from with the keyboard, H232:
``agents/cli/picker.py``; where the terminal cannot draw one, a numbered list is printed),
``/queue [clear|drop N|edit N|send N|hold TEXT|resume]`` (H225: an edited message keeps its place), ``/copy`` (the last answer, OSC 52), ``/where`` (directory, git
branch, battery), ``/keys``, ``/exit``. Everything else — ``/help``, ``/recap``,
any hub command — goes to the hub as a message, where the command plane judges it.

A message typed while a turn runs is queued and sent, in order, when the turn ends. After
Ctrl+C the hub keeps what is sent to that conversation unsent (H060): each message is answered
with its number, ``/queue`` lists them, ``/queue send N`` sends one and ``/queue resume`` lets
new messages run again. An older hub has no such list; there the messages wait here.

H223 — the turn is streamed (``POST /chat/stream``): the answer is drawn line by line as
its tokens arrive, with a one-line tool trail, while the prompt stays open. The turn's
questions still come through ``GET /chat/pending`` (header ``X-Nerva-Pending: poll``) and
Ctrl+C still stops it (``POST /chat/interrupt``, the turn's own id). A hub without the
stream route gets ``POST /chat``. ``nerva chat -i "first message" [--image PATH]`` sends a
first message on start; a clean exit, and an exit on an internal error or a signal, print
how to resume the conversation (``nerva chat -i -r ID``). A chat that was killed prints
nothing: the next one offers it (``open_chats``) and reads its unfinished reply on
(``GET /chat/stream/live``, ``POST /chat/stream/attach``).

Security: nothing the hub or the model writes is ever executed here; their text is
stripped of control sequences, C1 controls and bidi/zero-width characters before it is
drawn. The editor is the owner's own ``$VISUAL``/``$EDITOR`` argv (no shell). A line that
looks like a key, a token or a stated password/PIN is kept out of the history file,
which is never followed through a symlink.
"""

from __future__ import annotations

import collections
import contextlib
import json
import os
import re
import shutil
import signal
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

if TYPE_CHECKING:
    from .line_editor import LineEditor
    from .open_chats import OpenChat

#: Client-side commands. A hub command of the same name is shadowed in this client
#: only (``/sessions``, ``/new`` and the rest are the hub's and are not here).
LOCAL_COMMANDS: dict[str, str] = {
    "/edit": "compose the message in $VISUAL/$EDITOR (also Ctrl+X Ctrl+E)",
    "/image": "attach an image file to the next message (it goes to the vision model)",
    "/paste-image": "attach the clipboard's image to the next message",
    "/switch": "choose one of your sessions with the arrow keys; /switch N, /switch <id> or /switch new",
    "/preload": "show selected preload skills; /preload clear removes them",
    "/skills": "choose a skill with the arrow keys; it begins your next message",
    "/model": "choose this conversation's model with the arrow keys; /model N or /model <id> switches the hub "
              "to one of its local models (owner only); "
              "/model status, default, --once or <provider>:<model> are this conversation's",
    "/queue": "messages waiting here for the running turn (/queue clear, drop N, edit N in its place) and unsent on the hub "
              "(/queue send N, edit #N <new words>, drop #N, hold <message>, resume)",
    "/attached": "files the replies here handed over; /attached N saves one in this folder, /attached N PATH elsewhere",
    "/copy": "copy the last answer to the clipboard (OSC 52; the terminal must allow it)",
    "/where": "this terminal: working directory, git branch and battery",
    "/inspect": "what this conversation can do right now: status, tools, skills, MCP servers and its prompt; "
                "/inspect tools (skills, mcp, prompt, status) shows one of them whole (owner only)",
    "/mouse": "the mouse in the draft and its menus: /mouse on, /mouse off (as shipped: the terminal selects and scrolls)",
    "/keys": "the keyboard reference",
    "/exit": "leave (also /quit, Ctrl+D, or Ctrl+C twice)",
    "/quit": "leave",
}

#: H243: the first word after a client command, for Tab. The hub completes the rest of its own.
LOCAL_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "/switch": ("new",),
    "/preload": ("clear",),
    "/inspect": ("tools", "skills", "mcp", "prompt", "status"),
    "/queue": ("clear", "drop", "edit", "send", "hold", "resume"),
}

#: What /keys prints.
KEY_HELP: tuple[str, ...] = (
    "Enter            send",
    "Alt+Enter        newline (Shift+Enter too, where the terminal sends it apart); a trailing \\ continues",
    "Ctrl+C           clear the draft · stop the running turn · press twice to exit",
    "Ctrl+D           exit (in the console of Windows: Ctrl+Z, then Enter)",
    "Ctrl+X Ctrl+E    compose in $VISUAL/$EDITOR (also /edit)",
    "Ctrl+L           redraw",
    "Esc Esc          discard the draft (Ctrl+Y brings it back)",
    "Tab / Shift+Tab  cycle completions: /commands and their arguments, @file: paths, @diff and @url:",
    "Up / Down        history",
    "Ctrl+A/E/W/U/K/Y and the other readline chords edit the line",
    *(f"{name:<16} {text}" for name, text in LOCAL_COMMANDS.items()),
)

HISTORY_LIMIT = 1000
#: H235: what /copy can carry, and the battery warning's level and polling interval.
COPY_LIMIT = 64_000
BATTERY_WARN = 15
BATTERY_POLL_SECONDS = 60.0
EXIT_ARM_SECONDS = 3.0
#: H060: how long a Stop that found no hub is offered to it again, and how often. The hub
#: keeps a reply nobody reads for longer, so it would go on writing.
STOP_RETRY_SECONDS = 300.0
STOP_RETRY_EVERY = 2.0
#: H223: how long a reply that another reader seems to have is asked for again.
REATTACH_WAIT_SECONDS = 5.0
#: The cards that wait. The plain list ends after a hundred; this one also has those put off, left out here.
CARDS = "/autonomy/approvals?postponed=true"
#: What an ``@`` can name (``agents.core.context_refs``): a file, the working diff, a web page.
REFERENCE_KINDS = ("@file:", "@diff", "@url:")
#: Tab asks the hub for a word or for ``@file:`` paths with this budget; an unreachable hub is not
#: asked again for COMPLETION_BACKOFF seconds, so Tab never freezes the prompt.
COMPLETION_TIMEOUT = 1.0
COMPLETION_BACKOFF = 30.0
#: The variable that turns the history file off (``NERVA_`` or ``JARVIS_`` spelling).
HISTORY_ENV = "JARVIS_CHAT_HISTORY"
#: ``readline``: GNU readline, or what the system has, in the place of this client's own editor.
EDITOR_ENV = "JARVIS_CHAT_EDITOR"
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")

#: readline bindings (GNU syntax). Each is data, so a test can read the table.
READLINE_BINDINGS: tuple[str, ...] = (
    "set enable-bracketed-paste on",
    "set editing-mode emacs",
    "set show-all-if-ambiguous on",
    # newline in the draft: Alt+Enter, and Shift+Enter where the terminal can say so
    r'"\e\r": "\C-v\C-j"',
    r'"\e\n": "\C-v\C-j"',
    r'"\e[13;2u": "\C-v\C-j"',
    r'"\e[27;2;13~": "\C-v\C-j"',
    # Ctrl+X Ctrl+E: hand the draft to /edit
    r'"\C-x\C-e": "\C-a/edit \C-j"',
    # Esc Esc: discard the draft into the kill ring
    r'"\e\e": kill-whole-line',
    # Tab / Shift+Tab cycle completions
    r'"\t": menu-complete',
    r'"\e[Z": menu-complete-backward',
    r'"\C-l": clear-screen',
)

#: What macOS's libedit can do of these. It has no bracketed paste and no newline in a draft.
LIBEDIT_BINDINGS: tuple[str, ...] = ("bind ^I rl_complete", r'bind "\e\e" em-kill-line')
#: What /keys says instead of the table's own lines where the editor is not GNU readline.
_PLAIN_KEYS: dict[str, str | None] = {
    "Alt+Enter": "\\ and Enter      the message goes on in the next line (or /edit; a paste of several lines is several messages)",
    "Ctrl+X Ctrl+E": None,
}
_NO_EDITOR_KEYS = {**_PLAIN_KEYS, "Ctrl+L": None, "Esc Esc": None, "Tab / Shift+Tab": None,
                   "Up / Down": "Up / Down        what you typed in this window", "Ctrl+A/E": None}


#: What /keys says in this client's own editor (``line_editor``).
OWN_KEYS: tuple[str, ...] = (
    "Enter            send",
    "Alt+Enter        newline (Shift+Enter too, where the terminal sends it apart; or \\ and Enter)",
    "Ctrl+C           clear the draft (Ctrl+Y brings it back) · stop the running turn · press twice to exit",
    "Ctrl+D           exit, on an empty draft",
    "Ctrl+G           compose in $VISUAL/$EDITOR (also Ctrl+X Ctrl+E and /edit); Enter then sends",
    "Ctrl+V           attach the picture on the clipboard (text: your terminal's own paste key)",
    "Tab / Shift+Tab  complete /commands and their arguments, @file: paths, @diff and @url:; Up, Down, Enter and Esc in the menu",
    "Up / Down        rows of the draft, then the messages that wait here, then the history",
    "Ctrl+R           find in the history; Enter takes what is found into the draft (Ctrl+Y: what was there)",
    "Ctrl+O           choose the hub's local model",
    "Ctrl+X Ctrl+S    choose a session",
    "Ctrl+X Ctrl+N    send the first message that waits, and only that one",
    "Ctrl+X Ctrl+D    remove the waiting message that is in the draft",
    "Ctrl+X Ctrl+A    answer what the turn asks; your draft stays",
    "Ctrl+X Ctrl+B    speak: once to begin, once to end; the words come into the draft",
    "Esc Esc          discard the draft (Up or Ctrl+Y brings it back)",
    "Ctrl+X Ctrl+U    undo (also Ctrl+_)",
    "Ctrl+L           redraw",
    "Mouse            /mouse on: click places the cursor or takes a line of a menu, dragging selects "
    "(Alt+W copies, Ctrl+X cuts), the wheel moves in menus, long drafts and the history",
    "Ctrl+A/E/B/F/P/N/W/U/K/Y/T, Alt+B/F/D/Y/U/L/C and Ctrl+Z work as in a shell",
)


def key_help(editor: str) -> list[str]:
    """What /keys prints for *editor*: ``own``, or where that cannot draw ``readline``, ``libedit``
    (macOS) or ``none`` (Windows)."""
    if editor == "own":
        return [*OWN_KEYS, *(f"{name:<16} {text}" for name, text in LOCAL_COMMANDS.items())]
    other = {"libedit": _PLAIN_KEYS, "none": _NO_EDITOR_KEYS}.get(editor, {})
    lines = []
    for line in KEY_HELP:
        name = next((key for key in other if line.startswith(key)), None)
        line = line if name is None else other[name]
        if line is not None and not line.startswith("/mouse"):
            lines.append(line.replace(" (also Ctrl+X Ctrl+E)", "") if other else line)
    return lines


# ── key policy (pure) ────────────────────────────────────────────────────────

def ctrl_c_action(draft: str, *, turn_running: bool, exit_armed: bool) -> str:
    """What Ctrl+C means now, in Hermes' order: ``clear`` a draft; else ``interrupt``
    a running turn; else ``exit`` when already armed; else ``arm`` the exit."""
    if draft:
        return "clear"
    if turn_running:
        return "interrupt"
    return "exit" if exit_armed else "arm"


def _hub_model_command(words: list[str]) -> bool:
    """H076: a ``/model`` that is the conversation's choice (the hub's command), not this
    client's picker: it carries a flag, a word only the hub knows, or a named provider."""
    return any(word.startswith("--") or word.lower() in ("status", "default", "reset")
               or word.lower().startswith(("lm-studio:", "ollama:", "gemini:", "anthropic:", "openrouter:"))
               for word in words)


def route_line(line: str) -> tuple[str, str]:
    """``(kind, rest)``: ``("local", "/cmd args")`` for a client command, ``("empty", "")``,
    ``("continue", text)`` for a line ending in a backslash, or ``("send", text)``."""
    if not line.strip():
        return "empty", ""
    if line.endswith("\\") and not line.endswith("\\\\"):
        return "continue", line[:-1]
    head = line.strip().split(maxsplit=1)[0]
    if head == "/model" and _hub_model_command(line.split()[1:]):
        return "send", line
    if head in LOCAL_COMMANDS:
        return "local", line.strip()
    return "send", line


def completions(text: str, *, line: str, begin: int, commands: Iterable[str],
                refs: Callable[[str], list[str]] | None = None,
                described: Iterable[tuple[str, str]] = (),
                ask: Callable[[str], list[str] | None] | None = None) -> list[str]:
    """Candidates for the word *text* that starts at *begin* in *line*.

    A ``/word`` at the start of the line completes from the hub's commands and this
    client's own; when no name starts with it, the closest names by name and
    *described* description are offered instead (H231/H235, ``agents.core.fuzzy_match``:
    ``/sesion`` → ``/sessions``, ``/quota`` → ``/usage``). *ask* gives what the hub itself
    completes the line to now (H243; None when it did not answer): a command it has since
    learned, a quick command, a skill, and a command's arguments. ``@file:prefix`` anywhere
    completes from *refs* (the hub's scope), and an ``@`` alone the kinds of reference."""
    before = line[:begin]
    if text.startswith("/") and not before.strip():
        asked = ask(text) if ask is not None and len(text) > 1 else None
        names = sorted(set(commands) | set(LOCAL_COMMANDS))
        matches = [name for name in names if name.startswith(text)]
        if matches or len(text) < 3:
            return matches + [name for name in asked or () if name.startswith(text) and name not in matches]
        if asked:
            return asked
        from agents.core.fuzzy_match import rank

        catalog = dict.fromkeys(names, "")
        catalog.update(LOCAL_COMMANDS)
        catalog.update({name: text for name, text in described if name in catalog})
        return rank(text, catalog.items(), limit=5)
    if text.startswith("@file:") and refs is not None:
        # The hub's refs are whole references already (``@file:path``, quoted when the
        # path has a space): used as they are, never prefixed again.
        prefix = text[len("@file:"):]
        return [ref for ref in refs(prefix) if ref.startswith("@file:")]
    if text.startswith("@"):
        return [kind for kind in REFERENCE_KINDS if kind.startswith(text)]
    typed = before.split()
    if typed and typed[0].startswith("/") and before[-1:].isspace():
        own = [word for word in LOCAL_ARGUMENTS.get(typed[0], ()) if len(typed) == 1 and word.startswith(text)]
        if typed[0] in LOCAL_COMMANDS and typed[0] != "/model":
            return own              # this client answers it, not the hub
        return (ask(before + text) if ask is not None else None) or []
    return []


# ── history ──────────────────────────────────────────────────────────────────

def history_path(environ: Mapping[str, str]) -> Path:
    """The history file in the user's own config directory — not the hub's data root,
    so it is in no hub backup: ``$XDG_CONFIG_HOME/nerva``, ``%APPDATA%\\Nerva`` on
    Windows, ``~/Library/Application Support/Nerva`` on macOS, else ``~/.config/nerva``.
    Read from *environ* (the CLI's own environment), never from the hub's settings."""
    import sys

    def absolute(name: str) -> Path | None:
        value = (environ.get(name) or "").strip()
        return Path(value) if value and os.path.isabs(value) else None

    home = absolute("HOME") or absolute("USERPROFILE") or Path(os.path.expanduser("~"))
    xdg = absolute("XDG_CONFIG_HOME")
    if xdg is not None:
        base = xdg / "nerva"
    elif sys.platform == "win32":
        base = (absolute("APPDATA") or home / "AppData" / "Roaming") / "Nerva"
    elif sys.platform == "darwin":
        base = home / "Library" / "Application Support" / "Nerva"
    else:
        base = home / ".config" / "nerva"
    return base / "chat_history.jsonl"


def history_enabled(environ: Mapping[str, str]) -> bool:
    """``NERVA_CHAT_HISTORY=off`` (or ``JARVIS_CHAT_HISTORY``) keeps no history file;
    unset or anything unrecognised keeps it (the default)."""
    from agents.core.env_config import resolve_spellings, truthy

    value, _ = resolve_spellings(environ, HISTORY_ENV)
    return truthy(value, True)


#: A password, passcode, passphrase or PIN stated in plain words ("my pin is 4821",
#: "password: hunter2", "parola este ..."): kept out of the history like a token.
_STATED_SECRET = re.compile(
    r"\b(?:pin(?:\s*code)?|pass(?:word|code|phrase)|passwd|pwd|parol[aă]|codul?\s+pin)s?\b"
    r"[^\n]{0,40}?(?:\bis\b|\bwas\b|\beste\b|\be\b|[:=])\s*\S",
    re.IGNORECASE)


def keep_out_of_history(entry: str) -> bool:
    """Whether *entry* must not be remembered: a key/token shape, or a stated secret."""
    from .chat_prompts import looks_like_secret

    return bool(_STATED_SECRET.search(entry)) or looks_like_secret(entry)


_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _refuse_link(path: Path) -> None:
    """A history path (or its folder) that is a symlink is not ours to follow."""
    if path.is_symlink() or path.parent.is_symlink():
        raise OSError(f"{path} is a symbolic link; the history is not kept there")


def load_history(path: Path, limit: int = HISTORY_LIMIT) -> list[str]:
    """Entries of the history file, oldest first (one JSON string per line, so a
    multi-line message stays one entry). A file someone else can read is not trusted
    to be ours: it is re-permissioned, not skipped, and a broken line is ignored. A
    symlinked path is refused (``O_NOFOLLOW``), so the history never reads another file."""
    try:
        _refuse_link(path)
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW)
    except OSError:
        return []
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            with contextlib.suppress(OSError):
                if os.fstat(handle.fileno()).st_mode & 0o077 and hasattr(os, "fchmod"):
                    os.fchmod(handle.fileno(), 0o600)
            raw = handle.read()
        if os.name == "nt":
            from agents.core.persistence.private_file import harden_private_file

            with contextlib.suppress(OSError):
                harden_private_file(path)
    except (OSError, UnicodeDecodeError):
        return []
    entries: list[str] = []
    for row in raw.splitlines():
        try:
            value = json.loads(row)
        except ValueError:
            continue
        if isinstance(value, str) and value.strip():
            entries.append(value)
    return entries[-limit:]


def append_history(path: Path, entry: str, limit: int = HISTORY_LIMIT) -> bool:
    """Append one entry (owner-only file, 0600); the file is cut to *limit* entries.

    Never through a symlink: the file is opened ``O_NOFOLLOW``, and the trimmed copy is
    written to a fresh ``O_CREAT|O_EXCL|O_NOFOLLOW`` 0600 file that is then renamed over it."""
    if not entry.strip() or keep_out_of_history(entry):
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        _refuse_link(path)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | _NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), 0o600)
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if os.name == "nt":
            from agents.core.persistence.private_file import harden_private_file

            harden_private_file(path)
        entries = load_history(path, limit=limit * 2)
        if len(entries) > limit:
            import secrets

            temp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.writelines(json.dumps(e, ensure_ascii=False) + "\n" for e in entries[-limit:])
                if os.name == "nt":
                    from agents.core.persistence.private_file import harden_private_file

                    harden_private_file(temp)
                os.replace(temp, path)
            except OSError:
                with contextlib.suppress(OSError):
                    os.unlink(temp)
                raise
        return True
    except OSError:
        return False


# ── editor ───────────────────────────────────────────────────────────────────

def compose_in_editor(environ: Mapping[str, str], draft: str, *, err: Any,
                      run: Callable[[list[str], str], int] | None = None) -> str | None:
    """The owner's ``$VISUAL``/``$EDITOR`` on *draft* in an owner-only (0600) temporary
    file that is removed afterwards; the saved text, or None (said why) when it failed."""
    import tempfile

    from .nerva import _editor_argv, _editor_failure, _plain, _run_editor

    argv = _editor_argv(environ)
    fd, temporary = tempfile.mkstemp(prefix="nerva-chat-", suffix=".md")   # 0600 by mkstemp
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(draft)
        if os.name == "nt":
            from agents.core.persistence.private_file import harden_private_file

            harden_private_file(temporary)
        try:
            status = (run or _run_editor)(argv, temporary)
        except OSError as exc:
            err.write(f"editor {_plain(argv[0], 80)} {_editor_failure(exc)} — set $VISUAL or $EDITOR\n")
            return None
        if status != 0:
            err.write(f"editor exited {status}; the draft is unchanged\n")
            return None
        return Path(temporary).read_text(encoding="utf-8").rstrip("\n")
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temporary)


# ── the REPL ─────────────────────────────────────────────────────────────────

@dataclass
class Outgoing:
    message: str
    images: list[str] = field(default_factory=list)
    clipboard_image: bool = False
    preload_skills: list[str] = field(default_factory=list)
    skills_generation: int = 0
    #: H223: not a message: a reply that is still being written, to go on reading.
    reattach: dict[str, str] | None = None


def _editable(item: Outgoing) -> bool:
    return item.reattach is None


#: The signals that end this program from outside; the last is Windows' Ctrl+Break.
_ENDS = ("SIGTERM", "SIGHUP", "SIGBREAK")


class _Ended(BaseException):
    """H223: the system told this program to end (SIGTERM, a closed terminal)."""


class _ChatGone(Exception):
    """The hub no longer has the conversation a message was for; it ran nothing (H697)."""


def _chat_is_gone(exc: Any) -> bool:
    """The hub's exact word for it, not the 404 of a hub without the route."""
    return exc.status == 404 and "session_not_found" in (exc.reason, exc.code)


class Repl:
    """One interactive chat. The main thread reads the keyboard; one worker thread
    runs turns, one at a time, from the queue. Questions a turn asks (clarify,
    secrets) and approval cards it queued are answered on the main thread."""

    #: H223: this chat's file while it is open (``open_chats``), the conversation the hub named
    #: for a turn whose end has not come, the chats that ended without closing, and those of them
    #: the person was told of.
    open_file: OpenChat | None = None
    _named: str | None = None
    #: A picture that Ctrl+V took from the clipboard, until its message was sent.
    _pictures: Path | None = None
    offered: list[dict[str, Any]] | tuple[()] = ()
    told: list[dict[str, Any]] | tuple[()] = ()
    _told_to_end = 0
    _modes_at_start: Any = None
    _leaving = False
    #: What was written while the editor or a list had the screen, to be drawn after it; None at other times.
    _unsaid: list[tuple[Callable[[str], None], str]] | None = None

    def __init__(self, ctx, *, session_id: str | None = None, agent: str | None = None,
                 reasoning: str | None = None, model: str | None = None, provider: str | None = None,
                 history: bool = True,
                 reader: Callable[[str], str] | None = None, readline_module: Any = None,
                 skills: Iterable[str] = (), terminal: Any = None) -> None:
        self.ctx = ctx
        self.session_id = session_id
        self.agent = agent
        self.reasoning = reasoning
        self.asked_model, self.asked_provider = model, provider      # H364: sent with every message here
        self.skills = list(skills)
        self._skills_generation = 0
        self.history_file = history_path(ctx.environ) if history and history_enabled(ctx.environ) else None
        self._reader = reader or input
        self._rl = readline_module
        self._lock = threading.RLock()
        self._wake = threading.Condition(self._lock)
        self.queue: collections.deque[Outgoing] = collections.deque()
        #: H225: the queued message whose words are in the draft. It keeps its place; it and what
        #: is behind it wait until Enter saves it or Ctrl+C leaves it as it was.
        self.editing: Outgoing | None = None
        #: H224: the one message that may go while the others are held.
        self._one: Outgoing | None = None
        #: (kind, payload, session) — the session is the asking turn's, not the current one
        self.asks: collections.deque[tuple[str, Any, str | None]] = collections.deque()
        self._cards_shown: set[int] = set()            # approval cards the person answered or left queued here
        self.running = False
        #: The turn on the wire: its session and turn id as sent, the switch generation
        #: it was sent in, its kind. A /switch during it never retargets Ctrl+C (review M2)
        #: and is not undone by its reply (review M3).
        self.inflight: dict[str, Any] | None = None
        self._generation = 0
        #: Ctrl+C stopped a turn: queued messages wait for the next Enter (review m5).
        self.queue_held = False
        #: A Stop the hub has not answered yet: what is queued waits with it (H395).
        self.stop_unanswered = False
        #: H697: the open conversation was deleted elsewhere. Messages wait until /switch.
        self.gone = False
        self._refs_down_until = 0.0
        self.stopped = False
        self.exit_armed_at: float | None = None
        self.staged_images: list[str] = []
        self.staged_clipboard = False
        self.commands: list[str] = []
        #: (command, card-safe description) from the hub's catalog, for fuzzy completion
        self.described: list[tuple[str, str]] = []
        self.continued: list[str] = []
        self._draft_at_interrupt = ""
        self._prefill = ""
        self._prompt = ""
        self._reading = False
        self._ctrl_c_read = False
        self._worker: threading.Thread | None = None
        #: H223: None until a turn tried ``/chat/stream``; False when the hub has no stream
        #: route (every later turn uses ``POST /chat``).
        self._stream_ok: bool | None = None
        self._startup: Outgoing | None = None
        #: H235: the last answer (for /copy), and the battery's last reading and warning
        self.last_answer = ""
        self.files: list[dict[str, Any]] = []      # H580: what the replies here handed over, in order
        self._battery_checked = 0.0
        self._battery_warned: int | None = None
        #: H224: this client's own line editor, and the microphone; None without a terminal for them.
        self._ed: LineEditor | None = self._own_editor(terminal) if terminal is not None else None

    def _own_editor(self, terminal: Any) -> LineEditor:
        from .line_editor import LineEditor
        from .talk import Talk

        def beside(action: Callable[[], None]) -> Callable[[], None]:
            def run() -> None:
                try:
                    action()
                except Exception as exc:  # noqa: BLE001 - a key that fails never costs the draft
                    from .nerva import _plain

                    self.say(f"that did not work: {_plain(exc, 200)}")
            return run

        editor = LineEditor(
            terminal, self._lock,
            complete=lambda word, line, begin: completions(
                word, line=line, begin=begin, commands=self.commands, refs=self.file_refs, described=self.described,
                ask=self.slash_words),
            queued=self._pick_waiting, status=self._under_the_draft, keep=lambda text: not keep_out_of_history(text),
            cancel=lambda: self.talk.drop(),
            actions={name: beside(action) for name, action in {
                "editor": lambda: self._key_editor(editor), "picture": self._key_picture,
                "model": lambda: self._key_model(editor), "sessions": lambda: self._key_sessions(editor),
                "send one": self.send_one, "drop": lambda: self._key_drop(editor), "answer": self._key_answer,
                "copy": lambda: self._key_copy(editor), "talk": self._key_talk}.items()})
        self.talk = Talk(self.ctx.client, self.say, editor.later, changed=editor.refresh)
        return editor

    @property
    def _drafts(self) -> bool:
        """Whether this terminal has a draft that text can be put into."""
        return self._rl is not None or self._ed is not None

    # output -----------------------------------------------------------------
    @contextlib.contextmanager
    def _quiet(self) -> Iterator[None]:
        """The editor, or a list to choose from (H232), has the screen: what a running turn writes comes after it."""
        with self._lock:
            self._unsaid = []
        try:
            yield
        finally:
            with self._lock:
                unsaid, self._unsaid = self._unsaid, None
                for write, text in unsaid or ():
                    write(text)

    def compose(self, draft: str) -> str | None:
        with self._quiet():
            return compose_in_editor(self.ctx.environ, draft, err=self.ctx.err)

    def _tty_err(self) -> bool:
        from .nerva import _is_tty

        return _is_tty(self.ctx.err) and (self.ctx.environ.get("TERM") or "").lower() != "dumb"

    def say(self, text: str = "") -> None:
        with self._above():
            if self._unsaid is not None:
                self._unsaid.append((self.say, text))
                return
            stream = self.ctx.err
            try:
                if self._reading and self._ed is None and self._tty_err():
                    stream.write("\r\x1b[K")
                stream.write(text + "\n")
                stream.flush()
            except (OSError, ValueError, AttributeError):
                return
            self._redraw()

    def answer(self, text: str) -> None:
        from .nerva import _answer_text

        with self._above():
            if self._unsaid is not None:
                self._unsaid.append((self.answer, text))
                return
            if self._reading and self._ed is None and self._tty_err():
                with contextlib.suppress(OSError, ValueError):
                    self.ctx.err.write("\r\x1b[K")
            try:
                self.ctx.out.write(_answer_text(text).rstrip("\n") + "\n")
                self.ctx.out.flush()
            except (OSError, ValueError):
                pass
            self._redraw()

    def _above(self) -> Any:
        """What is written under this lock stands above the open prompt and its draft."""
        return self._ed.above() if self._ed is not None else self._lock

    def draft(self) -> str:
        """What is typed on the open line. macOS's libedit still names the last line sent when
        nothing is typed yet; that one ends with its newline."""
        if self._ed is not None:
            return self._ed.draft.text
        if self._rl is None:
            return ""
        try:
            typed = str(self._rl.get_line_buffer())
        except Exception:  # noqa: BLE001 - a draft that cannot be read is not drawn
            return ""
        return "" if typed.endswith("\n") and self._libedit() else typed

    def _libedit(self) -> bool:
        return (getattr(self._rl, "backend", "") == "editline"
                or "libedit" in (getattr(self._rl, "__doc__", "") or ""))

    def editor(self) -> str:
        return "own" if self._ed is not None else "none" if self._rl is None else "libedit" if self._libedit() else "readline"

    def _redraw(self) -> None:
        """Put the prompt and the draft back under what was just written (the caller holds the
        lock). By hand: GNU readline's own redisplay sees nothing changed and draws nothing, and
        libedit's starts a history search at the next key."""
        if not self._reading or self._ed is not None or not self._tty_err():
            return
        from .nerva import _answer_text

        with contextlib.suppress(OSError, ValueError, AttributeError):
            self.ctx.err.write(self._prompt + _answer_text(self.draft()))
            self.ctx.err.flush()

    def _can_choose(self) -> bool:
        from .picker import usable

        return usable(self.ctx.inp, self.ctx.err, self.ctx.environ)

    def choose(self, title: str, rows: Iterable[tuple[str, str, str, bool]]) -> tuple[bool, str | None]:
        """H232: ``(asked, value)`` — a list of ``(value, label, about, current)`` rows to choose from
        with the keyboard. ``(False, None)`` where this terminal cannot draw one, or there is
        nothing in it. A reply that is being written goes on; its lines wait for the list to close."""
        from . import picker

        listed = [picker.Row(*row) for row in rows]
        if not listed or not self._can_choose():
            return False, None
        with self._quiet():
            return True, picker.choose(listed, title, inp=self.ctx.inp, out=self.ctx.err)

    # setup ------------------------------------------------------------------
    def load_catalog(self) -> None:
        from .client import HubError

        try:
            reply = self.ctx.client().get("/api/commands")
        except HubError:
            return
        from .chat_prompts import card_safe

        rows = reply.get("commands") if isinstance(reply, dict) else None
        names = []
        described = []
        for row in rows if isinstance(rows, list) else []:
            command = row.get("command") if isinstance(row, dict) else None
            if isinstance(command, str) and re.fullmatch(r"/[a-z0-9][a-z0-9_-]{0,63}", command):
                names.append(command)
                described.append((command, card_safe(row.get("description"))[:200]))
        self.commands = names
        self.described = described

    def _completion_items(self, method: str, path: str, body: Any = None) -> list[Any] | None:
        """The ``items`` of one completion route, or None. Asked with a short budget; an
        unreachable hub is not asked again for a while, so Tab never freezes the prompt."""
        from .client import HubError, HubUnavailable

        if time.monotonic() < self._refs_down_until:
            return None
        client = self.ctx.client()
        request = getattr(client, "request", None)
        try:
            if callable(request) and _accepts(request, "timeout"):
                reply = request(method, path, body, timeout=COMPLETION_TIMEOUT)
            else:
                reply = client.get(path) if body is None else client.post(path, body)
        except HubUnavailable:
            self._refs_down_until = time.monotonic() + COMPLETION_BACKOFF
            return None
        except HubError:
            return None
        items = reply.get("items") if isinstance(reply, dict) else None
        return items if isinstance(items, list) else None

    def slash_words(self, line: str) -> list[str] | None:
        """H243: what the hub completes the last word of the slash *line* to, None when it did
        not say (an older hub has no such route). A value a terminal cannot show is left out."""
        from .chat_prompts import terminal_unsafe

        body = {"line": line.lstrip(), **({"agent": self.agent} if self.agent else {})}
        items = self._completion_items("POST", "/api/commands/complete", body)
        if items is None:
            return None
        values = [item.get("value") if isinstance(item, dict) else None for item in items[:50]]
        return [value for value in values
                if isinstance(value, str) and 0 < len(value) <= 200 and not terminal_unsafe(value)]

    def file_refs(self, prefix: str) -> list[str]:
        """The hub's ``@file:`` references for *prefix* (``GET /api/context-refs``), as the
        hub wrote them. A reference with a control, bidi or zero-width character is dropped,
        not drawn (and not "fixed": it would not resolve)."""
        from .chat_prompts import terminal_unsafe

        items = self._completion_items("GET", f"/api/context-refs?prefix={quote(prefix[:1024], safe='')}")
        refs = []
        for item in items if isinstance(items, list) else []:
            ref = item.get("ref") if isinstance(item, dict) else None
            if isinstance(ref, str) and ref.startswith("@file:") and len(ref) <= 2048 \
                    and not terminal_unsafe(ref):
                refs.append(ref)
        return refs[:200]

    def install_readline(self) -> None:
        if self._ed is not None:
            for entry in load_history(self.history_file) if self.history_file is not None else ():
                self._ed.note_sent(entry)
            return
        rl = self._rl
        if rl is None:
            return
        libedit = self._libedit()
        with contextlib.suppress(Exception):
            rl.set_auto_history(False)
        rl.set_completer_delims(" \t\n\"'")
        if libedit:
            for binding in LIBEDIT_BINDINGS:
                rl.parse_and_bind(binding)
        else:
            for binding in READLINE_BINDINGS:
                rl.parse_and_bind(binding)
        state: dict[str, list[str]] = {}

        def complete(text: str, index: int) -> str | None:
            if index == 0:
                line = rl.get_line_buffer()
                state["c"] = completions(text, line=line, begin=rl.get_begidx(),
                                         commands=self.commands, refs=self.file_refs,
                                         described=self.described, ask=self.slash_words)
            options = state.get("c", [])
            return options[index] if index < len(options) else None

        rl.set_completer(complete)
        if self.history_file is not None:
            for entry in load_history(self.history_file):
                rl.add_history(entry)

        def prefill() -> None:
            if self._prefill:
                rl.insert_text(self._prefill)
                self._prefill = ""
                rl.redisplay()

        rl.set_pre_input_hook(prefill)

    # the keyboard -----------------------------------------------------------
    def _on_sigint(self, signum, frame) -> None:
        self._draft_at_interrupt = self.draft()
        raise KeyboardInterrupt

    def read_line(self, prompt: str) -> str | None:
        """One line; None at end of input. Ctrl+C is handled here (never raised)."""
        self._draft_at_interrupt = ""
        self._ctrl_c_read = False
        if self._ed is not None:
            return self._read_own(self._ed)
        self._prompt, self._reading = prompt, True
        try:
            return self._reader(prompt)
        except EOFError:
            return None
        except KeyboardInterrupt:
            self._ctrl_c_read, self._reading = True, False         # the open line is gone
            self.on_ctrl_c(self._draft_at_interrupt)
            return ""
        finally:
            self._reading = False

    def _read_own(self, editor: LineEditor) -> str | None:
        prefill, self._prefill = self._prefill, ""
        if prefill:
            editor.prefill(prefill, waiting=self.editing is not None)
        try:
            return editor.read(self.prompt)
        except EOFError:
            return None
        except KeyboardInterrupt:
            self._ctrl_c_read = True
            self.on_ctrl_c(editor.dropped)
            return ""

    # keys that do something beside the draft (H224) --------------------------
    def _under_the_draft(self) -> str:
        """One line under the draft: what a key does now that it does not do at other times."""
        if self.talk.status:
            return self.talk.status
        item = self.editing
        if item is None:
            return ""
        return f"message {self._place(item)} waits · Enter saves · Ctrl+C leaves it · Ctrl+X Ctrl+D removes it"

    def _pick_waiting(self, step: int, text: str) -> str | None | bool:
        """Up and Down among the messages that wait here: the words of the next one, None past the
        first or the last, False while the one in the draft has changes that are not saved. The
        *step* is 0 for the first of them, coming from the history."""
        with self._wake:
            items = [item for item in self.queue if _editable(item)]
            at = next((at for at, item in enumerate(items) if item is self.editing), None)
            if at is not None and self.editing is not None and text != self.editing.message:
                return False
            if at is None:
                goal = 0 if step == 0 else len(items) - 1 if step < 0 else -1
            else:
                goal = at + step
            self.editing = items[goal] if 0 <= goal < len(items) else None
            self._wake.notify_all()
            return self.editing.message if self.editing is not None else None

    def _key_editor(self, editor: LineEditor) -> None:
        draft = editor.draft
        text = self.compose(draft.text)
        if text is not None:
            draft.replace(text)

    def _key_picture(self) -> None:
        """Take the picture that is on the clipboard now: what is there when the message goes may be another."""
        from .nerva import _clipboard_image, _plain

        raw, why = _clipboard_image(self.ctx.environ)
        if raw is None:
            self.say(f"nothing attached: {_plain(why.removeprefix('--clipboard-image: '), 200)}. "
                     "Text comes with your terminal's own paste key (Ctrl+Shift+V, on a Mac Cmd+V)")
            return
        if self._pictures is None:
            import tempfile

            self._pictures = Path(tempfile.mkdtemp(prefix="nerva-chat-"))         # 0700
        file = self._pictures / f"clipboard-{time.time_ns()}"
        fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        self.stage_image(str(file))

    def _key_model(self, editor: LineEditor) -> None:
        found = self._local_models()
        if found is None:
            return
        if not found:
            self.say("no local model the hub can switch to")
            return
        editor.offer("The hub's local model, for every chat (Enter chooses, Esc closes)",
                       [f"{mid}  ({provider}){' · now' if active else ''}" for mid, provider, active in found],
                       lambda at: self.model(found[at][0]),
                       next((at for at, row in enumerate(found) if row[2]), 0))

    def _key_sessions(self, editor: LineEditor) -> None:
        found = self._sessions()
        if found is None:
            return
        rows = [("new", "the hub's current conversation"), *found]
        editor.offer("Go on in another conversation (Enter chooses, Esc closes)",
                       [f"{sid}  {title}{' · this one' if sid == self.session_id else ''}" for sid, title in rows],
                       lambda at: self.switch(rows[at][0]),
                       next((at for at, row in enumerate(rows) if row[0] == self.session_id), 0))

    def _key_drop(self, editor: LineEditor) -> None:
        with self._wake:
            item, self.editing = self.editing, None
            at = self._place(item) if item is not None else 0
            if at:
                del self.queue[at - 1]
            self._wake.notify_all()
        if item is None:
            self.say("no waiting message is in your draft: Up takes one, /queue lists them")
            return
        editor.leave_waiting()
        self.say(f"dropped queued message {at}" if at else "that message no longer waits")
        self._note_open()

    def _key_answer(self) -> None:
        if not self.asks:
            self.say("nothing asks you anything now")
        self.answer_asks()

    def _key_copy(self, editor: LineEditor) -> None:
        self._to_clipboard(editor.copied)

    def _key_talk(self) -> None:
        import sys

        self.talk.press(sys.platform, shutil.which)

    def send_one(self) -> None:
        """Send the first message that waits, and only that one: one held here after a Stop, else the
        first that waits unsent on the hub. One behind a running turn goes when that ends."""
        with self._wake:
            here = next((item for item in self.queue if _editable(item)), None)
            held = self.queue_held and not self.gone and here is not None
            if held and self.editing is not here:
                self._one = here
                self._wake.notify_all()
        if here is not None:
            if not held:
                self.say("(the first message waits for "
                         + ("a conversation: /switch chooses one)" if self.gone else
                            "the hub's answer to the Stop)" if self.stop_unanswered else
                            "the running turn and goes when it ends; Ctrl+C on an empty draft stops that turn)"))
            elif self.editing is here:
                self.say("(the first message is in your draft: Enter saves and sends it)")
            return
        number = self._first_on_hub()
        if number is None:
            self.say("(no message waits)")
        else:
            self.submit(f"/queue send {number}", remember=False)

    def _first_on_hub(self) -> int | None:
        from .client import HubError

        with self._lock:
            session = self.session_id
        listed: Any = None
        if session:
            with contextlib.suppress(HubError):
                listed = self.ctx.client().get(f"/chat/held?session_id={quote(session, safe='')}")
        items = listed.get("items") if isinstance(listed, dict) else None
        return next((item["number"] for item in items or () if isinstance(item, dict) and item.get("state") == "held"
                     and type(item.get("number")) is int), None)

    def mouse(self, rest: str) -> None:
        if self._ed is None:
            self.say("the mouse needs this chat's own line editor, which this terminal does not run")
        elif rest in ("on", "off"):
            self._ed.mouse = rest == "on"
            self.say("the mouse works in the draft and its menus; hold Shift to select text as your terminal does. "
                     "/mouse off gives it back" if rest == "on" else "the mouse is your terminal's again")
        else:
            self.say(f"the mouse is {'on' if self._ed.mouse else 'off'}: /mouse on, /mouse off")

    def on_ctrl_c(self, draft: str) -> str:
        armed = self.exit_armed_at is not None and time.monotonic() - self.exit_armed_at < EXIT_ARM_SECONDS
        editing = self.editing is not None
        action = ctrl_c_action(draft or "".join(self.continued) or ("edit" if editing else ""),
                               turn_running=self.running, exit_armed=armed)
        if action == "clear":
            self.continued = []
            self.exit_armed_at = None
            if editing:
                self.leave_edit()
            else:
                self.say("(draft cleared)")
        elif action == "interrupt":
            self.exit_armed_at = None
            self.interrupt()
        elif action == "exit":
            self.stopped = True
        else:
            self.exit_armed_at = time.monotonic()
            self.say("(press Ctrl+C again to exit, or Ctrl+D)")
        return action

    def interrupt(self) -> None:
        """Stop the turn on the wire — the one that was sent, in the session it was sent
        to, whatever /switch did since (review M2). Nothing is sent when no turn is, and a
        request always names the turn (its session, or the turn id sent with it)."""
        with self._lock:
            turn = dict(self.inflight) if self.inflight else None
        if turn is None:
            self.say("(nothing to stop)")
            return
        if turn.get("kind") == "vision":
            self.say("an image turn cannot be stopped from here; it finishes on its own")
            return
        body = {key: turn[key] for key in ("session_id", "turn_id") if turn.get(key)}
        if not body:
            self.say("this turn cannot be stopped yet (the hub has not named its conversation); "
                     "it finishes on its own")
            return
        later = False
        self.stop_unanswered = True                  # what is queued waits for the hub's answer (H395)
        try:
            later = self._stop_now(turn, body)
        finally:
            if not later:
                with self._wake:
                    self.stop_unanswered = False
                    self._wake.notify_all()

    def _stop_now(self, turn: dict[str, Any], body: dict[str, Any]) -> bool:
        """Offer the Stop once. True when the hub was out of reach and it is offered again."""
        from .client import HubError, HubUnavailable

        try:
            reply = self._post_stop(body)
        except HubError as exc:
            if isinstance(exc, HubUnavailable):
                # H177: the reply may be waiting for the connection to come back; that wait ends here.
                with self._lock:
                    if self.inflight is not None and self.inflight.get("turn_id") == turn.get("turn_id"):
                        self.inflight["stopped"] = True
                self.say("no hub is reachable, so the turn was not stopped there; "
                         "this terminal no longer waits for a lost connection"
                         + (" and offers the Stop again until the hub answers" if body.get("turn_id") else ""))
                if body.get("turn_id"):          # a session alone could name a later turn by then
                    threading.Thread(target=self._stop_later, args=(body,), name="nerva-chat-stop", daemon=True).start()
                    return True
            elif exc.status in (404, 405):
                self.say("this hub cannot stop a turn; it will finish on its own")
            elif exc.status in (401, 403):
                self.say("this terminal's credential cannot stop the turn")
            else:
                self.say(f"the turn was not stopped (HTTP {exc.status})")
            return False
        count = reply.get("interrupted") if isinstance(reply, dict) else None
        if type(count) is int and count > 0:
            with self._lock:
                if self.inflight is not None and self.inflight.get("turn_id") == turn.get("turn_id"):
                    self.inflight["stopped"] = True
                # the stopped turn's questions are moot; approvals already queued stay
                kept = [ask for ask in self.asks if ask[0] != "question"]
                self.asks.clear()
                self.asks.extend(kept)
                on_hub = reply.get("held") is True
                held = 0 if on_hub else len(self.queue)
                self.queue_held = held > 0
            self.say("(stopping the turn… a step that is already running may still finish)")
            if on_hub:
                self.say("(new messages in this conversation wait unsent on the hub: /queue lists them, "
                         "/queue send N sends one, /queue resume lets new ones run again)")
            if held:
                self.say(f"({held} queued message(s) held: Enter sends them, /queue clear drops them)")
        else:
            self.say("(nothing to stop: the turn had already finished)")
        return False

    def _post_stop(self, body: dict[str, Any]) -> Any:
        """Stop the turn and hold what comes after it; an older hub knows only the first."""
        from .client import HubError, HubUnavailable

        client = self.ctx.client()
        try:
            return client.post("/chat/interrupt", {**body, "hold": True})
        except HubError as exc:
            if exc.status in (502, 503, 504):        # a proxy answers for a hub that is out of reach
                raise HubUnavailable(client.base_url, f"HTTP {exc.status}") from exc
            if exc.status != 422:
                raise
            return client.post("/chat/interrupt", body)

    def _stop_later(self, body: dict[str, Any]) -> None:
        """H395: what was typed before the hub answered the Stop is sent by the person, not by its return."""
        try:
            self._offer_stop(body)
        finally:
            with self._wake:
                self.stop_unanswered = False
                self.queue_held = self.queue_held or bool(self.queue)
                waiting = len(self.queue)
                self._wake.notify_all()
            if waiting:
                self.say(f"({waiting} queued message(s) held: Enter sends them, /queue clear drops them)")

    def _offer_stop(self, body: dict[str, Any]) -> None:
        """H060: the hub was out of reach when the turn was stopped here, and it goes on with a
        reply nobody reads. Offer it the same Stop until it answers."""
        from .client import HubError, HubUnavailable

        until = time.monotonic() + STOP_RETRY_SECONDS
        while not self.stopped and time.monotonic() < until:
            time.sleep(STOP_RETRY_EVERY)
            try:
                reply = self._post_stop(body)
            except HubUnavailable:
                continue
            except HubError as exc:
                self.say(f"(the hub answers again but refused the Stop (HTTP {exc.status}); the turn may still be running)")
                return
            count = reply.get("interrupted") if isinstance(reply, dict) else None
            if type(count) is int and count > 0:
                self.say("(the hub answers again: the turn was stopped there"
                         + ("; new messages wait unsent on the hub, /queue lists them)" if reply.get("held") is True
                            else ")"))
            else:
                self.say("(the hub answers again: there was no turn left to stop. It may have finished, "
                         "so check the conversation)")
            return
        self.say("(the turn could not be stopped: the hub did not answer. It may still finish there)")

    def inspect(self, section: str) -> None:
        """H227: what the next message of this conversation would find (``GET /api/admin/inspector``)."""
        from urllib.parse import urlencode

        from .client import HubError, HubUnavailable
        from .nerva import (
            INSPECT_SECTIONS,
            _answer_text,
            _no_session,
            inspector_summary,
            render_inspector,
        )

        if section and section not in INSPECT_SECTIONS:
            self.say(f"/inspect takes one of: {', '.join(INSPECT_SECTIONS)}")
            return
        asked = [("agent", self.agent or "jarvis"), *([("session", self.session_id)] if self.session_id else []),
                 *([("section", INSPECT_SECTIONS[section])] if section else [])]
        try:
            found = self.ctx.client().get(f"/api/admin/inspector?{urlencode(asked)}")
        except HubUnavailable:
            self.say("no hub is reachable")
            return
        except HubError as exc:
            self.say("only the owner can look: this terminal has no admin token" if exc.status in {401, 403}
                     else _no_session(exc))
            return
        if not isinstance(found, dict):
            self.say("the hub's answer is malformed")
            return
        if not self.session_id:
            self.say("(no message was sent yet: this is what a first one would find)")
        for line in render_inspector(found, only=INSPECT_SECTIONS[section]) if section else inspector_summary(found):
            for part in _answer_text(line).split("\n"):
                self.say(part)
        if not section:
            self.say("/inspect tools, skills, mcp or prompt shows that part whole")

    # client commands --------------------------------------------------------
    def local(self, line: str) -> None:
        try:
            self._local(line)
        finally:
            self._note_open()

    def _local(self, line: str) -> None:
        head, _, rest = line.partition(" ")
        rest = rest.strip()
        if head in ("/exit", "/quit"):
            self.stopped = True
        elif head == "/keys":
            for text in key_help(self.editor()):
                self.say(text)
        elif head == "/edit":
            text = self.compose(rest)
            if self._drafts:
                self._prefill = rest if text is None else text      # a failed editor loses no draft
            elif text is not None and text.strip():
                self.submit(text)
        elif head == "/image":
            self.stage_image(rest)
        elif head == "/paste-image":
            self.staged_clipboard = True
            self.say("the clipboard's image goes with your next message (to the vision model)")
        elif head == "/queue":
            self.queue_command(rest)
        elif head == "/mouse":
            self.mouse(rest)
        elif head == "/inspect":
            self.inspect(rest)
        elif head == "/switch":
            self.switch(rest)
        elif head == "/preload":
            if not rest:
                self.say("preload skills: " + (", ".join(self.skills) if self.skills else "none"))
            elif rest == "clear":
                self.clear_skills()
            else:
                self.say("usage: /preload [clear]")
        elif head == "/model":
            self.model(rest)
        elif head == "/skills":
            self.pick_skill()
        elif head == "/copy":
            self.copy_answer()
        elif head == "/attached":
            self.attached(rest)
        elif head == "/where":
            for line in self.where_lines():
                self.say(line)

    # where it runs (H235) ---------------------------------------------------
    def where_lines(self) -> list[str]:
        from . import term_info

        def absolute(name: str) -> Path | None:
            value = (self.ctx.environ.get(name) or "").strip()
            return Path(value) if value and os.path.isabs(value) else None

        try:
            cwd = Path.cwd()
        except OSError:
            return ["working directory: (gone)"]
        home = absolute("HOME") or absolute("USERPROFILE")
        branch = term_info.git_branch(cwd, home)
        charge = term_info.battery()
        parts = [term_info.cwd_label(cwd, home),
                 f"git {branch}" if branch else "not in a git repository"]
        if charge is not None:
            parts.append(charge.label())
        return [" · ".join(parts)]

    def attached(self, rest: str) -> None:
        """H580: list the files of this chat's replies, or save one of them."""
        from .client import HubError
        from .reply_files import save, size_words

        number, _, where = rest.partition(" ")
        if not self.files:
            self.say("no reply here has handed over a file yet")
            return
        if not number:
            for at, file in enumerate(self.files, start=1):
                self.say(f"[{at}] {file['name']} ({size_words(file['size'])})")
            return
        if not number.isascii() or not number.isdigit() or not 1 <= int(number) <= len(self.files):
            self.say("usage: /attached [N [PATH]], with N from the list /attached shows")
            return
        try:
            path = save(self.ctx.client(), self.files[int(number) - 1],
                        Path(os.path.expanduser(where.strip().strip("'\""))) if where.strip() else Path.cwd())
        except HubError as exc:
            self.say("not saved: the hub no longer keeps this file; look in outputs/ of the hub's data folder"
                     if exc.status == 404 else f"not saved: {exc}")
        except (OSError, ValueError) as exc:
            self.say(f"not saved: {exc}")
        else:
            self.say(f"saved {path}")

    def copy_answer(self) -> None:
        from .nerva import _answer_text

        text = _answer_text(self.last_answer).strip("\n")
        if not text:
            self.say("no answer to copy yet")
            return
        self._to_clipboard(text)

    def _to_clipboard(self, text: str) -> None:
        from . import term_info

        sequence = term_info.osc52(text, self.ctx.environ)
        if sequence is None:
            self.say("that is too long to copy through the terminal")
            return
        with self._lock:
            try:
                self.ctx.out.write(sequence)
                self.ctx.out.flush()
            except (OSError, ValueError):
                return
        self.say(f"copied {len(text):,} characters (OSC 52: a terminal that does not allow it ignores this)")

    def _poll_battery(self) -> None:
        """Battery polling on its own timer thread, every BATTERY_POLL_SECONDS while the
        chat runs (at the prompt and during a turn alike; review m1)."""
        while not self.stopped:
            with contextlib.suppress(Exception):
                self.check_battery()
            with self._wake:
                if self.stopped:
                    return
                self._wake.wait(BATTERY_POLL_SECONDS)

    def check_battery(self, *, now: float | None = None) -> None:
        """Battery polling: at most once a minute, a warning when the battery is
        discharging at or below BATTERY_WARN %, again for every 5 points it drops."""
        from . import term_info

        now = time.monotonic() if now is None else now
        if now - self._battery_checked < BATTERY_POLL_SECONDS:
            return
        self._battery_checked = now
        charge = term_info.battery()
        if charge is None or charge.charging or charge.percent > BATTERY_WARN:
            self._battery_warned = None
            return
        if self._battery_warned is not None and charge.percent > self._battery_warned - 5:
            return
        self._battery_warned = charge.percent
        self.say(f"battery {charge.percent}% and discharging")

    def stage_image(self, path: str) -> None:
        from .nerva import VISION_MAX_IMAGES, _plain, _read_image

        if not path:
            self.say("usage: /image PATH")
            return
        path = os.path.expanduser(path.strip().strip("'\""))
        raw, why = _read_image(path)
        if raw is None:
            self.say(f"not attached: {_plain(why, 200)}")
            return
        if len(self.staged_images) + 1 > VISION_MAX_IMAGES:
            self.say(f"one turn carries up to {VISION_MAX_IMAGES} images")
            return
        self.staged_images.append(path)
        self.say(f"attached {_plain(os.path.basename(path), 80)}; it goes with your next message "
                 "to the vision model (not to an agent or this conversation)")

    def queue_command(self, rest: str) -> None:
        verb, _, words = rest.partition(" ")
        words = words.strip()
        if verb in ("send", "hold", "resume"):      # the hub's own list (H060)
            self.submit(f"/queue {rest}")
            return
        if verb == "drop" and (words.startswith("#") or (words.isdigit() and int(words) > len(self.queue))):
            self.submit(f"/queue drop {words}")
            return
        if verb == "edit" and words.startswith("#"):
            self.edit_on_hub(words)
            return
        if verb == "edit":
            self.edit_queued(words)
            return
        if not rest:
            self.waiting_lines()
            return
        with self._lock:
            if rest == "clear":
                dropped = len(self.queue)
                self.queue.clear()
                self.say(f"dropped {dropped} queued message(s)")
                return
            if rest.startswith("drop"):
                arg = rest[4:].strip()
                if arg.isdigit() and 1 <= int(arg) <= len(self.queue):
                    del self.queue[int(arg) - 1]
                    self.say(f"dropped queued message {arg}")
                else:
                    self.say("usage: /queue drop N")
                return
        self.say("usage: /queue [clear|drop N|edit N|edit N <new words>|edit #N <new words>|send N|hold <message>|resume]")

    # one queued message, changed where it stands (H225) ----------------------
    def edit_queued(self, words: str) -> None:
        """``/queue edit N`` puts the message in the draft, or in the editor where this terminal has
        no draft to put it in; ``/queue edit N <new words>`` changes it at once."""
        number, _, new = words.partition(" ")
        with self._wake:
            waiting = list(self.queue)
            at = int(number) if number.isascii() and number.isdigit() else 0
            if not 1 <= at <= len(waiting) or not _editable(waiting[at - 1]):
                self.say("usage: /queue edit N (/queue lists what waits here), or /queue edit #N <new words> "
                         "for one on the hub")
                return
            item = self.editing = waiting[at - 1]
        if new.strip():
            self.save_edit(new)
        elif self._drafts:
            self._prefill = item.message
            self.say(f"message {at} is in your draft: Enter saves it in its place, Ctrl+C leaves it as it was"
                     + ("; what is behind it waits" if at < len(waiting) else ""))
        else:
            text = self.compose(item.message)
            if text is None:
                self.leave_edit()
            else:
                self.save_edit(text)

    def _place(self, item: Outgoing) -> int:
        """Where *item* stands in the queue, from 1; 0 when it is there no more (under the lock)."""
        return next((at for at, other in enumerate(self.queue, 1) if other is item), 0)

    def leave_edit(self) -> None:
        """End the edit; the queued message stays as it was."""
        with self._wake:
            item, self.editing = self.editing, None
            at = self._place(item) if item is not None else 0
            self._wake.notify_all()
        if at:
            self.say(f"(message {at} is as it was)")

    def save_edit(self, text: str) -> None:
        """The words in the draft become the queued message, in its place, with its images and skills."""
        from .nerva import CHAT_MAX_CHARS

        item = self.editing
        if item is not None and text == item.message:
            self.leave_edit()
            return
        if item is None or not text.strip():
            self.leave_edit()
            if item is not None:
                self.say("(an empty message is not saved; /queue drop N removes one)")
            return
        if len(text) > CHAT_MAX_CHARS:
            self.say(f"not saved: {len(text):,} characters, and one turn carries up to {CHAT_MAX_CHARS:,}")
            if self._drafts:
                self._prefill = text                   # still that message's edit
            else:
                self.leave_edit()
            return
        head, _, rest = text.strip().partition(" ")
        command, now = head.startswith("/"), head.lower() == "/steer"
        with self._wake:
            at = self._place(item)
            self.editing = None
            if at and now and self.running:            # guidance goes to the turn that runs, not after it
                del self.queue[at - 1]
            elif at:
                now = False
                item.message = text
                if command:                            # as when it is typed (submit)
                    item.preload_skills = []
            self._wake.notify_all()
        if at and now:
            self.submit(text)
            return
        self._remember(text)
        if head.lower() in {"/new", "/reset"} or (head.lower() == "/agent" and rest.strip()):
            self.clear_skills(quiet_if_empty=True, keep_waiting=self.gone)
        if at:
            self.say(f"(message {at} is changed and keeps its place)")
        else:                                          # its conversation's end took it with it
            self.say("(that message no longer waits; what you wrote is sent as a new one)")
            self.submit(text, remember=False)

    def edit_on_hub(self, words: str) -> None:
        """H193: change a message that waits on the hub, at once: the reply that runs is not waited for."""
        from .client import HubError, HubUnavailable

        mark, _, text = words.partition(" ")
        number, session = mark[1:], self.session_id
        if not (number.isascii() and number.isdigit()) or not text.strip():
            self.say("usage: /queue edit #N <new words>")
            return
        client = self.ctx.client()
        try:
            listed = client.get(f"/chat/held?session_id={quote(session, safe='')}") if session else {}
            item = next((item for item in listed.get("items") or [] if item.get("number") == int(number)
                         and item.get("state") == "held"), None)
            if item is None:
                self.say(f"no message #{int(number)} waits on the hub in this conversation; /queue lists them")
                return
            client.post(f"/chat/held/{item['id']}/edit",
                        {"session_id": session, "was": item["text"], "text": text.strip()})
        except HubUnavailable:
            self.say(f"! the hub did not confirm the change of message #{int(number)}; /queue shows what it holds")
            return
        except HubError as exc:
            self.say(f"! message #{int(number)} was not changed (HTTP {exc.status}): a command cannot wait, and one that was "
                     "sent, dropped or changed meanwhile stays as it is. /queue lists what waits")
            return
        self.say(f"changed message #{int(number)} on the hub; it still waits: /queue send {int(number)} sends it")

    def waiting_lines(self) -> None:
        """What waits in this terminal for the running turn, then what waits unsent on the hub."""
        from .client import HubError
        from .nerva import _plain

        with self._lock:
            here = [f"  {index}. {_plain(item.message, 100)}" for index, item in enumerate(self.queue, 1)
                    if _editable(item)]
            session = self.session_id
        hub: Any = None
        if session:
            with contextlib.suppress(HubError):           # an older hub, or none
                hub = self.ctx.client().get(f"/chat/held?session_id={quote(session, safe='')}")
        items = [item for item in (hub.get("items") or [] if isinstance(hub, dict) else []) if isinstance(item, dict)]
        for line in here:
            self.say(line)
        if isinstance(hub, dict) and hub.get("paused") is True:
            self.say("this conversation is paused since you stopped a reply: new messages wait. /queue resume lets them run")
        for item in items:
            cut = " (was sent, its reply was cut off: check what it did; it is not sent again)" \
                if item.get("state") == "unconfirmed" else ""
            self.say(f"  #{_plain(item.get('number'), 10)} on the hub{cut}: {_plain(item.get('text'), 100)}")
        if items:
            self.say("/queue send N sends one, /queue edit #N <new words> changes it, /queue drop #N removes it")
        elif not here:
            self.say("nothing queued")

    def _sessions(self) -> list[tuple[str, str]] | None:
        """The hub's list of this person's sessions, as (id, title); None (said why) without one."""
        from .chat_prompts import card_safe
        from .client import HubError

        try:
            listing = self.ctx.client().get("/sessions")
        except HubError as exc:
            self.say(f"cannot list your sessions (HTTP {exc.status})")
            return None
        rows = [r for r in ((listing or {}).get("sessions") or []) if isinstance(r, dict)] \
            if isinstance(listing, dict) else []
        ids = []
        for row in rows:
            sid = row.get("resume_id") or row.get("session_id") or row.get("id")
            if isinstance(sid, str) and _SESSION_ID.match(sid):
                ids.append((sid, card_safe(row.get("title") or "")[:60]))
        return ids

    def switch(self, rest: str) -> None:
        if rest == "new":
            with self._lock:
                self.clear_skills(quiet_if_empty=True, keep_waiting=self.gone)
                self.session_id, self.gone = None, False
                self._generation += 1
            self.say("the next message starts in the hub's current conversation "
                     "(send /new to start a fresh one)")
            return
        ids = self._sessions()
        if ids is None:
            return
        if not rest:
            asked, picked = self.choose("Go on in", [(sid, title or "Untitled", sid, sid == self.session_id)
                                                     for sid, title in ids])
            if asked and picked in (None, self.session_id):
                return
            rest = picked or ""
        if not rest:
            if not ids:
                self.say("no sessions")
            for index, (sid, title) in enumerate(ids, 1):
                mark = "*" if sid == self.session_id else " "
                self.say(f" {mark}{index:>2}. {sid}  {title}")
            self.say("/switch N or /switch <id> continues that conversation")
            return
        chosen = None
        if rest.isdigit() and 1 <= int(rest) <= len(ids):
            chosen = ids[int(rest) - 1][0]
        elif any(sid == rest for sid, _ in ids) or any(row["session"] == rest for row in self.offered):
            chosen = rest
        if chosen is None:
            self.say("not one of your sessions; /switch lists them")
            return
        if self.running:
            self.say("switched; the running turn finishes in its own conversation "
                     "(Ctrl+C still stops it)")
        with self._lock:
            self.clear_skills(quiet_if_empty=True, keep_waiting=self.gone)
            self.session_id, self.gone = chosen, False
            self._generation += 1
        self.say(f"now in {chosen}")
        crashed = self._came_back(chosen)
        if self.running or not self.go_on_reading(wait=crashed):
            self.show_cut_off()
            self.offer_approvals()

    # after a crash (H223) ----------------------------------------------------
    def _note_open(self) -> None:
        """Keep this chat's file as it is now: where the conversation is, and what waits here."""
        file = self.open_file                          # the chat may close while a turn ends
        if file is None:
            return
        with self._lock:
            here = (self.inflight or {}).get("generation") == self._generation
            session = None if self.gone else (self._named if here else None) or self.session_id
            waiting = sum(1 for item in self.queue if item.reattach is None)
        file.note(session, waiting)

    def offer_left_open(self) -> bool:
        """Say which chats on this computer ended without closing. True when this one is such a
        chat, opened again."""
        if self.history_file is None:
            return False
        from .open_chats import FOLDER, OpenChat, left_open

        hub = _hub_name(self.ctx)
        folder = self.history_file.with_name(FOLDER)
        self.offered = left_open(folder, hub)
        self.open_file = OpenChat(folder, hub)
        crashed = bool(self.session_id) and self._came_back(self.session_id)
        self.told = self.offered[:3]
        for row in self.told:
            self.say(f"a chat here ended without closing: /switch {row['session']} goes on with it"
                     + _unsent(row["waiting"]))
        return crashed

    def _came_back(self, session: str) -> bool:
        """*session* is open again, so its chat that ended without closing is not offered any more.
        False when it had none."""
        from .open_chats import forget

        mine = [row for row in self.offered if row["session"] == session]
        if not mine:
            return False
        self.offered = [row for row in self.offered if row["session"] != session]
        self._note_open()                              # its own file first: never a moment with none
        forget(mine)
        self.say("the last chat here ended without closing; the conversation is as the hub kept it "
                 "(/recap shows the last of it)" + _unsent(mine[0]["waiting"]))
        return True

    def go_on_reading(self, *, wait: bool = False) -> bool:
        """Whether a reply of this conversation is still kept by the hub for a terminal that is
        gone. It is then read on from its first word, before anything else is sent. *wait*: that
        terminal was killed just now, and the hub may not have noticed yet."""
        from .client import HubError

        with self._lock:
            session, generation = self.session_id, self._generation
        if not session:
            return False
        path = f"/chat/stream/live?session_id={quote(session, safe='')}"
        until = time.monotonic() + (REATTACH_WAIT_SECONDS if wait else 0)
        while True:
            try:
                listed = self.ctx.client().get(path)
            except HubError:                           # an older hub, or not this credential's
                return False
            turns = [turn for turn in (listed.get("turns") if isinstance(listed, dict) else None) or ()
                     if isinstance(turn, dict) and all(isinstance(turn.get(k), str) for k in ("turn_id", "session_instance"))]
            if not turns:
                return False
            turn = turns[-1]
            if turn.get("attached") is not True:
                break
            if time.monotonic() >= until:              # a terminal the hub still believes in, or a page
                self.say("a reply is being written here and another window reads it; it is kept in the conversation")
                self.offer_approvals()
                return True
            time.sleep(0.2)
        self.say(f"{'the reply came' if turn.get('done') is True else 'the hub is still writing the reply'}"
                 f" to: {card_safe_line(str(turn.get('question') or ''))}")
        with self._wake:
            self.queue.appendleft(Outgoing("", reattach={
                "session": session, "turn_id": turn["turn_id"], "instance": turn["session_instance"],
                "generation": str(generation)}))
            self._wake.notify_all()
        return True

    def offer_approvals(self) -> None:
        """H654 — what the conversation just opened asked for and nobody decided: the terminal that
        was told may be gone. Asked beside the keyboard, like :meth:`show_cut_off`."""
        with self._lock:
            session, generation = self.session_id, self._generation
        if session:
            threading.Thread(target=self._offer_approvals, args=(session, generation), name="nerva-chat-approvals",
                             daemon=True).start()

    def _offer_approvals(self, session: str, generation: int) -> None:
        from .client import HubError

        client = self.ctx.client()
        sent = getattr(client, "_headers", dict)()
        if "x-user-token" in sent and "x-admin-token" not in sent:
            return                       # not the owner's: the hub would only refuse, and note it as a wrong sign-in
        try:
            listing = client.get(CARDS)
        except HubError:                 # an older hub, or none: the cards stay where they are
            return
        rows = listing.get("pending") if isinstance(listing, dict) else None
        ids = [row["id"] for row in rows if isinstance(row, dict) and type(row.get("id")) is int
               and row.get("asked_in_chat") == session and row.get("status") != "deferred"] if isinstance(rows, list) else []
        with self._lock:
            if generation != self._generation:
                return
            told = {task for kind, payload, _ in self.asks if kind == "approvals" for task in payload}
            ids = [task for task in ids if task not in told]
            if not ids:
                return
            self.asks.append(("approvals", ids, None))
        self.say(f"! {len(ids)} approval(s) asked for in this conversation still wait: press Enter to decide them here")

    def show_cut_off(self) -> None:
        """H678 — whether the last message of the conversation just opened has a whole reply. One
        that was cut off is shown as far as the hub kept it; nothing is sent again. Asked beside
        the keyboard: a chat that is answering keeps its reader waiting."""
        with self._lock:
            session, generation = self.session_id, self._generation
        if session:
            threading.Thread(target=self._show_cut_off, args=(session, generation), name="nerva-chat-cut-off",
                             daemon=True).start()

    def _show_cut_off(self, session: str, generation: int) -> None:
        from .client import HubError
        from .nerva import _plain

        try:
            view = self.ctx.client().get(f"/sessions/{quote(session, safe='')}/view")
        except HubError:                 # an older hub, or a chat that is answering: nothing to say
            return
        turns = view.get("turns") if isinstance(view, dict) else None
        asked = [row for row in turns or () if isinstance(row, dict) and row.get("role") == "user"]
        cut = asked[-1].get("interrupted_reply") if asked else None
        if not isinstance(cut, dict) or cut.get("live") is True or generation != self._generation:
            return
        words = cut.get("text") if isinstance(cut.get("text"), str) else ""
        self.say(f"the reply to your last message here was cut off: {_plain(asked[-1].get('content'), 100)}")
        if words.strip():
            self.answer(words)
            self.say("the reply stops there. Check what it did before you ask again; nothing is sent by itself")
        else:
            self.say("none of its text is kept. Check what it did before you ask again; nothing is sent by itself")

    def clear_skills(self, *, quiet_if_empty: bool = False, keep_waiting: bool = False) -> None:
        """End the selection of preload skills, and drop what was queued with it. *keep_waiting*
        (H697): those messages wait for a conversation and go out with the skills they have."""
        with self._wake:
            had_skills = bool(self.skills)
            self.skills = []
            self._skills_generation += 1
            for item in self.queue if keep_waiting else ():
                item.skills_generation = self._skills_generation
            kept = [item for item in self.queue if keep_waiting or not item.preload_skills]
            dropped = len(self.queue) - len(kept)
            self.queue.clear()
            self.queue.extend(kept)
            self._wake.notify_all()
        if had_skills:
            self.say("preload skills cleared")
        elif not quiet_if_empty and not dropped:
            self.say("no preload skills selected")
        if dropped:
            self.say(f"dropped {dropped} queued message(s) with preload skills")

    def _local_models(self) -> list[tuple[str, str, bool]] | None:
        """The hub's models it can switch to, as (id, provider, active); None (said why) without a list."""
        from .chat_prompts import card_safe
        from .client import HubError

        try:
            listing = self.ctx.client().get("/api/models/local")
        except HubError as exc:
            if exc.status in (401, 403):
                self.say("only the owner picks the model (this terminal has no admin credential)")
            else:
                self.say(f"cannot list the models (HTTP {exc.status})")
            return None
        rows = [r for r in ((listing or {}).get("models") or []) if isinstance(r, dict)] \
            if isinstance(listing, dict) else []
        return [(card_safe(r.get("id"))[:120], card_safe(r.get("provider"))[:20], r.get("active") is True)
                for r in rows
                if isinstance(r.get("id"), str) and r.get("provider") in ("lm-studio", "ollama")
                and r.get("available") is not False]

    def model(self, rest: str) -> None:
        from .chat_prompts import card_safe
        from .client import HubError

        client = self.ctx.client()
        if not rest and self._can_choose() and (rows := self._models_here()):
            asked, picked = self.choose("Model for this conversation", rows)
            if asked:
                if picked:
                    self._model_flag_ends()
                    self.submit(f"/model {picked}")      # the hub's own command, as if it were typed
                return
        pickable = self._local_models()
        if pickable is None:
            return
        if not rest:
            if not pickable:
                self.say("no local model the hub can switch to")
            for index, (mid, provider, active) in enumerate(pickable, 1):
                self.say(f" {'*' if active else ' '}{index:>2}. {mid}  ({provider})")
            if pickable:
                self.say("/model N or /model <id> switches (the hub's own switch, for the owner)")
            return
        chosen = None
        if rest.isdigit() and 1 <= int(rest) <= len(pickable):
            chosen = pickable[int(rest) - 1]
        else:
            chosen = next((row for row in pickable if row[0] == rest), None)
        if chosen is None:
            self.say("not one of the listed models")
            return
        try:
            reply = client.post("/api/models/local/switch", {"model": chosen[0], "provider": chosen[1]})
        except HubError as exc:
            self.say("only the owner picks the model" if exc.status in (401, 403)
                     else f"not switched (HTTP {exc.status})")
            return
        self._model_flag_ends()
        self.say(f"model: {card_safe((reply or {}).get('active') or chosen[0])[:120]}")

    def _models_here(self) -> list[tuple[str, str, str, bool]]:
        """The models the hub offers for a conversation, as rows; none where it does not say
        (an older hub, a guest), and then the hub's local models are listed instead."""
        from .chat_prompts import card_safe
        from .client import HubError

        try:
            offered = self.ctx.client().get("/api/chat/models")
        except HubError:
            return []
        rows: list[tuple[str, str, str, bool]] = []

        def add(items: Any, provider: Any, about: str) -> None:
            for item in items if isinstance(items, list) else []:
                model = item.get("model") if isinstance(item, dict) else None
                named = provider or (item.get("provider") if isinstance(item, dict) else None)
                if (isinstance(model, str) and isinstance(named, str) and not item.get("problem")
                        and re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}:[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,255}",
                                         f"{named}:{model}")):
                    rows.append((f"{named}:{model}", model, about or named, False))

        offered = offered if isinstance(offered, dict) else {}
        add(offered.get("local"), None, "")
        for cloud in offered.get("cloud") if isinstance(offered.get("cloud"), list) else []:
            if isinstance(cloud, dict) and not cloud.get("problem"):
                add(cloud.get("models"), cloud.get("provider"),
                    f"{card_safe(cloud.get('name'))[:40]}, the message leaves this machine")
        add(offered.get("committees"), None, "several models together")
        return rows

    def pick_skill(self) -> None:
        """H232 ``/skills``: the skill chosen begins the next message, which is still to be written."""
        from .client import HubError

        try:
            reply = self.ctx.client().get(f"/api/commands?agent={quote(self.agent or 'jarvis', safe='')}")
        except HubError as exc:
            self.say(f"cannot list the skills (HTTP {exc.status})")
            return
        rows = reply.get("shortcuts") if isinstance(reply, dict) else None
        names = [row["command"] for row in rows if isinstance(row, dict) and row.get("kind") == "skill"
                 and isinstance(row.get("command"), str) and re.fullmatch(r"/[a-z][a-z0-9_-]{0,63}", row["command"])] \
            if isinstance(rows, list) else []
        if not names:
            self.say("no skill to choose here (only the owner is shown them)")
            return
        asked, picked = self.choose("Skill", [(name, name[1:], "", False) for name in names])
        if not asked:
            for name in names:
                self.say(f"  {name}")
            self.say("/<skill> and what you want begins a message with that skill")
        elif picked:
            self._prefill = f"{picked} "

    def _model_flag_ends(self) -> None:
        """A model chosen in the chat is the newer word, so ``--model`` no longer covers it."""
        if self.asked_model or self.asked_provider:
            self.asked_model = self.asked_provider = None
            self.say("(--model and --provider of this terminal no longer apply)")

    # turns ------------------------------------------------------------------
    def steer_inflight(self, message: str, *, now: bool = False) -> bool:
        """H395: deliver mid-turn guidance to the running CLI turn via POST /chat/steer. H236: with *now*
        (``/redirect``) the model stops writing and the same answer goes on with the message at once."""
        from .client import HubError

        cleaned = message.strip()
        if not cleaned:
            self.say("usage: /redirect <message>" if now else "usage: /steer <instruction>")
            return True
        with self._lock:
            turn = dict(self.inflight) if self.inflight else None
        if turn is None:
            return False
        if turn.get("kind") == "vision":
            self.say("an image turn cannot be steered mid-flight; wait for it to finish")
            return True
        body = {key: turn[key] for key in ("session_id", "turn_id") if turn.get(key)}
        if not body:
            self.say("this turn cannot be steered yet (the hub has not named its conversation)")
            return True
        body["message"] = cleaned
        if now:
            body["now"] = True
        try:
            reply = self.ctx.client().post("/chat/steer", body)
        except HubError as exc:
            if exc.status == 404:
                self.say("(nothing to steer: the turn had already finished)")
            elif exc.status == 409:
                self.say("(the running turn's steering inbox is full; wait for the next step)")
            elif exc.status in (401, 403):
                self.say("this terminal's credential cannot steer the turn")
            elif exc.status == 422 and now:
                self.say("not sent: the message is over 4,000 characters, or this hub is older than /redirect")
            else:
                self.say(f"the turn was not steered (HTTP {exc.status})")
            return True
        if now:
            cut = isinstance(reply, dict) and reply.get("redirected") is True
            self.say("(the answer goes on with your message now)" if cut
                     else "(a step is still running; the answer goes on with your message as soon as it ends)")
            return True
        pending = reply.get("pending", 1) if isinstance(reply, dict) else 1
        self.say(f"(mid-turn guidance delivered; {pending} queued for the next step)")
        return True

    def _remember(self, text: str) -> None:
        if self.history_file is None:
            return
        append_history(self.history_file, text)
        if self._ed is not None and not keep_out_of_history(text):
            self._ed.note_sent(text)
        if self._rl is not None and not keep_out_of_history(text):
            with contextlib.suppress(Exception):
                self._rl.add_history(text)

    def submit(self, text: str, *, remember: bool = True) -> None:
        from .nerva import CHAT_MAX_CHARS

        if len(text) > CHAT_MAX_CHARS:
            self.say(f"not sent: {len(text):,} characters, and one turn carries up to {CHAT_MAX_CHARS:,}")
            self._prefill = text
            return
        stripped = text.strip()
        head, _, rest = stripped.partition(" ")
        if head.lower() in {"/steer", "/redirect"} and self.running:
            if self.history_file is not None:
                append_history(self.history_file, text)
            if self.steer_inflight(rest, now=head.lower() == "/redirect"):
                return
        if remember:
            self._remember(text)
        if head.lower() in {"/new", "/reset"} or (head.lower() == "/agent" and rest.strip()):
            self.clear_skills(quiet_if_empty=True, keep_waiting=self.gone)
        with self._lock:
            skills = (list(self.skills) if not stripped.startswith("/")
                      and not (self.staged_images or self.staged_clipboard) else [])
            generation = self._skills_generation
        if stripped.startswith("/") and self.skills:
            self.say("slash commands run without preload skills; selection stays for text turns")
        if (self.staged_images or self.staged_clipboard) and self.skills:
            self.say("image turns run without preload skills; selection stays for text turns")
        item = Outgoing(text, list(self.staged_images), self.staged_clipboard, skills, generation)
        self.staged_images, self.staged_clipboard = [], False
        with self._wake:
            busy = self.running or bool(self.queue)
            gone, unanswered = self.gone, self.stop_unanswered
            self.queue.append(item)
            self._wake.notify_all()
        self._note_open()
        if gone:
            self.say(f"({len(self.queue)} waiting: choose a conversation with /switch first)")
        elif unanswered:
            self.say(f"({len(self.queue)} waiting here, unsent, until the hub answers the Stop)")
        elif busy:
            self.say(f"(queued: {len(self.queue)} waiting for the running turn)")

    def _work(self) -> None:
        while True:
            with self._wake:
                while (not self.queue or (self.queue_held and self.queue[0] is not self._one) or self.stop_unanswered
                       or self.queue[0] is self.editing) and not self.stopped:
                    self._wake.wait(0.5)
                if self.stopped:
                    return
                item, self._one = self.queue.popleft(), None
                self.running = True
            try:
                if self._ed is not None:
                    self._ed.refresh()
                self._note_open()
                self.run_turn(item)
            except Exception as exc:  # noqa: BLE001 — a turn failing never ends the chat
                from .nerva import _plain

                self.say(f"the turn failed: {_plain(exc, 200)}")
            finally:
                with self._wake:
                    self.running, self._named = False, None
                    self._wake.notify_all()
                if self._ed is not None:
                    self._ed.refresh()
                self._note_open()
                self._forget_pictures(item)

    def _forget_pictures(self, item: Outgoing) -> None:
        for path in item.images:
            if self._pictures is not None and Path(path).parent == self._pictures and item not in self.queue:
                with contextlib.suppress(OSError):
                    os.unlink(path)

    def run_turn(self, item: Outgoing) -> None:
        import secrets

        with self._lock:
            if item.preload_skills and item.skills_generation != self._skills_generation:
                self.say("queued message was not sent: preload selection changed")
                return
            session, generation = self.session_id, self._generation
            self.inflight = {"session_id": session, "turn_id": None, "generation": generation,
                             "kind": "vision" if item.images or item.clipboard_image else "chat",
                             "stopped": False}
        try:
            if item.images or item.clipboard_image:
                self.vision_turn(item)
                return
            if item.reattach is not None:
                self._reattached(item.reattach, generation)
                return
            self._chat_turn(item, session, generation, secrets.token_hex(16))
        except _ChatGone:
            self._keep_unsent(item, generation)
        finally:
            with self._lock:
                self.inflight = None

    def _keep_unsent(self, item: Outgoing, generation: int) -> None:
        """H697: the conversation was deleted in another window. The message goes back to the
        front of the queue, and nothing is sent anywhere until the owner says where to go on."""
        with self._wake:
            item.skills_generation = self._skills_generation    # its skills go with it (H338)
            self.queue.appendleft(item)
            self.queue_held = True
            self.gone = self.gone or generation == self._generation
            waiting = len(self.queue)
            gone = self.gone
        self.say("this conversation is no longer available: it was deleted in another window or by a retention rule")
        if gone:
            self.say(f"your message was not sent; {waiting} waiting here. /switch lists your conversations; "
                     "/switch N or /switch new goes on there and sends what waits, /queue clear drops it")
        else:           # the owner had already moved on while it was on its way
            self.say(f"your message was not sent; {waiting} waiting here. Enter sends to the conversation you are "
                     "in now, /queue clear drops")

    def _terminal_client(self) -> Any:
        """The hub's client, saying what this terminal shows and which prompts it answers (H226)."""
        from .client import HubClient

        client = self.ctx.client()
        if isinstance(client, HubClient):
            client.shows_text = True
            client.answers = ("approval", "confirmation")
        return client

    def _active_custom_skin(self) -> Any:
        """Return the active CLI :class:`Skin` when a non-default or user YAML skin is selected."""
        try:
            from agents.core.env_alias import normalized
            from agents.core.paths import data_root
            from agents.core.skins import DEFAULT_SKIN_NAME, get_active_skin

            skins_dir = data_root(normalized(self.ctx.environ)) / "skins"
            skin = get_active_skin(env=self.ctx.environ, directory=skins_dir)
            return None if skin.name == DEFAULT_SKIN_NAME else skin
        except Exception:
            return None

    def _skin_color_on(self) -> bool:
        """Colour is drawn only when colour is enabled and neither output stream is redirected."""
        from .nerva import _is_tty

        if not (_is_tty(self.ctx.err) and _is_tty(self.ctx.out)):
            return False
        try:
            from agents.core.skins import _color_enabled

            return _color_enabled(self.ctx.environ)
        except Exception:
            return False

    def _paint_skin(self, text: str, hex_color: str) -> str:
        if not self._skin_color_on():
            return text
        from agents.core.skins import ansi_fg

        code = ansi_fg(hex_color, env=self.ctx.environ)
        return f"{code}{text}\x1b[0m" if code else text

    def _speaker_header(self, skin: Any, role: str) -> str:
        label = skin.branding["assistant_label" if role == "assistant" else "user_label"]
        slot = "assistant_name" if role == "assistant" else "user_name"
        return self._paint_skin(f"{label}:", skin.colors[slot])

    def _chat_turn(self, item: Outgoing, session: str | None, generation: int, turn_id: str) -> None:
        from .chat_prompts import POLL_SECONDS, TURN_TIMEOUT_SECONDS, _pending, _PollRefused
        from .client import HubError, HubUnavailable

        skin = self._active_custom_skin()
        if skin is not None and not item.message.lstrip().startswith("/"):
            self.say(self._speaker_header(skin, "user"))

        body: dict[str, Any] = {"message": item.message}
        if item.preload_skills:
            body["preload_skills"] = list(item.preload_skills)
        if session:
            body["session_id"] = session
        if self.agent:
            body["agent"] = self.agent
        if self.reasoning:
            body["reasoning"] = self.reasoning
        if item.message.split(maxsplit=1)[:1] == ["/model"] and item.message.split()[1:2] not in ([], ["status"], ["show"]):
            self._model_flag_ends()
        if self.asked_model:
            body["model"] = self.asked_model
        if self.asked_provider:
            body["provider"] = self.asked_provider
        client = self._terminal_client()
        if (self._stream_ok is not False and callable(getattr(client, "stream", None))
                and self._stream_turn(client, body, session, generation, turn_id)):
            return
        box: dict[str, Any] = {}
        # The turn id goes in a header (an older hub ignores it; the body's schema is
        # strict): before the hub names the conversation, Ctrl+C names the turn by it.
        post_kwargs: dict[str, Any] = {}
        if _accepts(client.post, "timeout"):
            post_kwargs["timeout"] = TURN_TIMEOUT_SECONDS
        if _accepts(client.post, "headers"):
            post_kwargs["headers"] = {"X-Nerva-Turn-Id": turn_id}
            with self._lock:
                if self.inflight is not None:
                    self.inflight["turn_id"] = turn_id

        def post() -> None:
            try:
                box["reply"] = client.post("/chat", body, **post_kwargs)
            except BaseException as exc:  # noqa: BLE001 — handed to this thread
                box["error"] = exc

        poster = threading.Thread(target=post, name="nerva-chat-post", daemon=True)
        poster.start()
        seen: set[str] = set()
        polling = True
        while poster.is_alive():
            poster.join(POLL_SECONDS)
            if not poster.is_alive() or not polling or (self.inflight or {}).get("stopped"):
                continue
            try:
                questions = _pending(client, body.get("session_id"))
            except _PollRefused:
                polling = False
                continue
            if questions is None:
                polling = False
                continue
            for question in questions:
                prompt_id = str(question.get("id", ""))
                if prompt_id and prompt_id not in seen:
                    seen.add(prompt_id)
                    self._asked(question, session)
        if "error" in box:
            exc = box["error"]
            if isinstance(exc, HubUnavailable):
                self.say("no hub is reachable; the message was not sent")
            elif isinstance(exc, HubError):
                if _chat_is_gone(exc):
                    raise _ChatGone from None
                from .nerva import _no_message_model, _plain

                why = _no_message_model(exc, body) or exc.reason
                self.say(f"the hub refused the turn (HTTP {exc.status}): {_plain(why, 400)}")
            else:
                raise exc
            return
        self.show_reply(box.get("reply"), generation=generation)

    def show_reply(self, reply: Any, *, generation: int | None = None, streamed: bool = False) -> None:
        """Draw a turn's reply. The conversation the hub names becomes this chat's only
        when the user has not switched since the turn was sent (review M3). *streamed*:
        the answer was already drawn as it arrived; only what follows it is drawn here."""
        from .nerva import _failure_lines, _pending_ids, _recall_lines

        if not isinstance(reply, dict):
            self.say("the hub's reply is malformed")
            return
        if isinstance(reply.get("reply"), str):
            self.last_answer = reply["reply"][:COPY_LIMIT]
        returned = reply.get("session_id")
        if isinstance(returned, str) and _SESSION_ID.match(returned):
            with self._lock:
                if generation is None or generation == self._generation:
                    self.session_id = returned
        if not streamed:
            for line in _recall_lines(reply):
                self.say(line)
            skin = self._active_custom_skin()
            if skin is not None:
                self.say(self._speaker_header(skin, "assistant"))
            self.answer(str(reply.get("reply", "")))
        for line in _failure_lines(reply):
            self.say(line)
        for notice in reply.get("notices") or []:
            if isinstance(notice, dict) and isinstance(notice.get("text"), str):
                from .chat_prompts import card_safe

                self.say(f"ℹ {card_safe(notice['text'])[:300]}")
        from .reply_files import listed, size_words

        for file in listed(reply):
            self.files.append(file)
            self.say(f"Attached [{len(self.files)}] {file['name']} ({size_words(file['size'])}) · "
                     f"/attached {len(self.files)} saves it")
        pending, _ = _pending_ids(reply.get("pending_approvals"))
        with self._lock:                               # H226: those shown while it ran are not shown again
            pending = [card for card in pending if card not in self._cards_shown]
        if pending:
            with self._lock:
                self.asks.append(("approvals", list(pending), None))
            self.say(f"! this turn queued {len(pending)} approval(s) — press Enter to decide them here")

    # streamed turns (H223) -------------------------------------------------
    def _stream_turn(self, client: Any, body: dict[str, Any], session: str | None,
                     generation: int, turn_id: str, path: str = "/chat/stream") -> bool:
        """Run the turn over ``POST /chat/stream``; False (nothing sent) when the hub has
        no stream route, so the caller falls back to ``POST /chat``. With the attach route it
        reads a turn that already runs; False when that one is gone."""
        from .chat_prompts import TURN_TIMEOUT_SECONDS
        from .client import HubError, HubUnavailable

        with self._lock:
            if self.inflight is not None:
                self.inflight["turn_id"] = turn_id
        done = threading.Event()
        watcher = threading.Thread(target=self._watch_questions,
                                   args=(client, body.get("session_id"), session, done),
                                   name="nerva-chat-questions", daemon=True)
        skin = self._active_custom_skin()
        announced_assistant = False

        def _draw_stream_line(line: str) -> None:
            nonlocal announced_assistant
            if skin is not None and not announced_assistant:
                announced_assistant = True
                self.say(self._speaker_header(skin, "assistant"))
            self.answer(line)

        feed = AnswerFeed(_draw_stream_line)
        trail = ToolTrail(skin=skin, paint=self._paint_skin if skin is not None else None)
        reply: dict[str, Any] | None = None
        again = path != "/chat/stream"
        events = client.stream(path, body if again else {**body, "tool_events": True}, timeout=TURN_TIMEOUT_SECONDS,
                               headers={"X-Nerva-Turn-Id": turn_id, "X-Nerva-Pending": "poll"},
                               stopped=lambda: bool((self.inflight or {}).get("stopped")))
        started = dropped = False
        try:
            for event in events:
                if event.get("type") == "reconnecting":   # H177: the client's own marker
                    dropped = True
                    feed.flush()
                    self.say("the connection dropped; picking up the same reply (nothing is sent again)")
                    continue
                if not started:
                    started = True
                    self._stream_ok = True
                    watcher.start()
                kind = event.get("type")
                if kind == "start" and isinstance(event.get("session_id"), str):
                    self._named = event["session_id"]
                    self._note_open()                     # a chat killed in its first turn is found again
                if kind == "token" and isinstance(event.get("text"), str):
                    feed.feed(event["text"])
                elif kind == "tool":
                    line = trail.line(event.get("event"))
                    if line:
                        feed.flush()
                        self.say(line)
                elif kind == "status":                    # H412: a compaction, or a page being read
                    line = status_line(event.get("status"))
                    if line:
                        feed.flush()
                        self.say(line)
                elif kind == "clarify" and isinstance(event.get("id"), str):
                    # A hub that ignored the poll header asks in the stream instead.
                    self._asked(event, session)
                elif kind == "end":
                    reply = {"reply": event.get("text"), "session_id": event.get("session_id"),
                             "pending_approvals": event.get("pending_approvals"),
                             "notices": event.get("notices"), "outcome": event.get("outcome"),
                             "attachments": event.get("attachments")}
                    break
        except HubError as exc:
            if again and not started:
                return False
            if not started and _chat_is_gone(exc):
                self._stream_ok = True             # the route is there: the refusal is its answer
                raise _ChatGone from None
            if not started and exc.status in (404, 405):
                self._stream_ok = False
                return False
            feed.flush()
            if isinstance(exc, HubUnavailable):
                from .nerva import _plain

                if started:
                    self.say(f"the turn's stream stopped: {_plain(exc.reason, 200)}")
                elif dropped:
                    self.say("the connection was lost after the message was sent, and the reply could not be "
                             "picked up; the hub may have run it, so check before you send it again")
                else:
                    self.say("no hub is reachable; the message was not sent")
            else:
                from .nerva import _no_message_model, _plain

                why = _no_message_model(exc, body) or exc.reason
                self.say(f"the hub refused the turn (HTTP {exc.status}): {_plain(why, 400)}")
            return True
        finally:
            done.set()
            close = getattr(events, "close", None)
            if callable(close):
                with contextlib.suppress(Exception):
                    close()
            if watcher.is_alive():
                watcher.join(2)
        drew = feed.close()
        if reply is None:
            self.say("the turn's stream ended without its end; the answer may be incomplete")
            return True
        if not drew:
            text = reply.get("reply")
            if isinstance(text, str) and text:
                if skin is not None and not announced_assistant:
                    announced_assistant = True
                    self.say(self._speaker_header(skin, "assistant"))
                self.answer(text)
        from .nerva import _recall_lines

        for line in _recall_lines(reply):
            self.say(line)
        self.show_reply(reply, generation=generation, streamed=True)
        return True

    def _reattached(self, kept: dict[str, str], generation: int) -> None:
        """Read on in a reply whose terminal is gone. Nothing is sent and nothing starts again."""
        from .client import HubError

        if kept["generation"] != str(generation):
            return                                     # the person went to another conversation first
        client = self._terminal_client()
        body = {"session_id": kept["session"], "expected_session_instance": kept["instance"]}
        try:
            if self._stream_turn(client, body, kept["session"], generation, kept["turn_id"],
                                 path="/chat/stream/attach"):
                self.offer_approvals()                 # those of earlier turns; its own came with its end
                return
        except (HubError, _ChatGone):
            pass
        self.show_cut_off()                            # it ended, or went elsewhere, in this moment
        self.offer_approvals()

    def _watch_questions(self, client: Any, asked_session: str | None, session: str | None,
                         done: threading.Event) -> None:
        """Poll ``GET /chat/pending`` while a streamed turn runs; hand each new question
        to the keyboard thread once (as the ``POST /chat`` path does)."""
        from . import chat_prompts

        seen: set[str] = set()
        pause = chat_prompts.POLL_SECONDS
        while not done.wait(pause):
            pause = chat_prompts.POLL_SECONDS
            if (self.inflight or {}).get("stopped"):
                continue
            try:
                questions = chat_prompts._pending(client, asked_session)
            except chat_prompts._PollRefused as refused:
                if refused.args[0] == 429:           # too often for now: a question still has to be seen
                    pause = 10.0
                    continue
                self.say(f"this terminal cannot read the turn's questions (HTTP {refused.args[0]}); "
                         "they wait until they are answered elsewhere or time out")
                return
            if questions is None:
                return
            for question in questions:
                prompt_id = str(question.get("id", ""))
                if prompt_id and prompt_id not in seen:
                    seen.add(prompt_id)
                    self._asked(question, session)

    def vision_turn(self, item: Outgoing) -> None:
        import argparse

        from .nerva import _vision_turn

        ns = argparse.Namespace(image=item.images, clipboard_image=item.clipboard_image, agent=None,
                                session=None, reasoning=None, remote_vision=None, json=False,
                                confirm_expensive=False, acknowledge_training=False)
        try:
            _vision_turn(ns, self.ctx, item.message, finish=lambda code, **_: code, oneshot=False)
        except Exception as exc:  # noqa: BLE001
            from .nerva import _plain

            self.say(f"the image turn failed: {_plain(exc, 200)}")

    def _asked(self, question: dict[str, Any], session: str | None) -> None:
        """What the running turn waits for goes to the keyboard, and the screen says so."""
        with self._lock:
            self.asks.append(("question", question, session))
        self.say("! the turn waits for your approval of an action — press Enter to decide it here"
                 if question.get("kind") == "approval" else
                 "? the turn asks you something — press Enter to answer it")

    def answer_asks(self) -> None:
        from .chat_prompts import UNREACHED, answer_question, decide_queued

        reader = self.ctx.secret_reader or _getpass(self.ctx)

        while True:
            with self._lock:
                if not self.asks:
                    return
                kind, payload, session = self.asks.popleft()
            again: Any = None                          # what the hub was out of reach for
            try:
                if kind == "question":
                    if payload.get("again") and not self._still_asked(payload, session):
                        continue
                    result = answer_question(self.ctx, self.ctx.client(), payload, reader, session)
                    again = {**payload, "again": True} if result == UNREACHED else None
                    if result in {"answered", "cancelled"} and type(payload.get("task_id")) is int:
                        with self._lock:
                            self._cards_shown.add(payload["task_id"])
                else:
                    unsettled: list[int] = []
                    decide_queued(self.ctx, payload, listed_at=CARDS, unsettled=unsettled, read_secret=reader)
                    again = unsettled or None
            except KeyboardInterrupt:
                self.say("(skipped)")
            if again is not None:
                with self._lock:
                    self.asks.appendleft((kind, again, session))
                self.say("(press Enter to try again)")
                return

    def _still_asked(self, question: dict[str, Any], session: str | None) -> bool:
        """Whether a question whose answer may have been lost still waits. An unreachable hub
        does not say, and then it is asked again."""
        from .chat_prompts import _pending, _PollRefused
        from .client import HubError

        try:
            waiting = _pending(self.ctx.client(), session, strict=True)
        except (HubError, _PollRefused):
            return True
        if waiting is None or any(row.get("id") == question.get("id") for row in waiting):
            return True
        self.say("the question is no longer waiting: it was answered, or its turn went on without it")
        return False

    # main loop --------------------------------------------------------------
    def prompt(self) -> str:
        skin = self._active_custom_skin()
        if skin is None:
            if self.continued:
                return "… "
            return "nerva (running)> " if self.running else "nerva> "
        if self.continued:
            return self._paint_skin("…", skin.colors["prompt"]) + " "
        sym = skin.branding["prompt_symbol"]
        head = f"{sym} (running)" if self.running else sym
        return self._paint_skin(head, skin.colors["prompt"]) + " "

    def step(self) -> bool:
        """Read and handle one line; False at end of input."""
        self.answer_asks()
        line = self.read_line(self.prompt())
        if line is None:
            if self._terminal_gone():
                raise _Ended(getattr(signal, "SIGHUP", signal.SIGTERM))      # its end is not a person's Ctrl+D
            if self.running:
                self.interrupt()
            return False
        if self.stopped:
            return False
        try:
            return self._handle(line)
        finally:
            if not self._ctrl_c_read and self.editing is None:
                self.release_queue()      # any Enter lets held messages go (review m5); an edit ends first

    def _handle(self, line: str) -> bool:
        if line.strip():
            self.exit_armed_at = None
        kind, text = route_line(line)
        if kind == "empty":
            if self.editing is not None and not self._ctrl_c_read and not self.continued:
                self.save_edit("")
            return True
        if kind == "continue":
            self.continued.append(text)
            return True
        if self.continued and kind == "local":
            # A client command (Ctrl+X Ctrl+E's "/edit", /exit, ...) acts on the
            # backslash-continued draft; it is never sent half-written (review m6).
            head, _, rest = text.partition(" ")
            draft = "\n".join([*self.continued, *([rest] if rest.strip() else [])])
            if head == "/edit":
                self.continued = []
                self.local(f"/edit {draft}")
            elif head in ("/exit", "/quit"):
                self.continued = []
                self.say("(the unsent draft was discarded)")
                self.local(head)
            else:
                self.local(text)          # the draft stays; the prompt still says "…"
            return True
        if self.continued:
            text = "\n".join([*self.continued, line])
            self.continued = []
            kind = "send"
        if kind == "local":
            if self.editing is not None and text.partition(" ")[0] != "/edit":
                self.leave_edit()        # the draft became a command for this client
            self.local(text)
        elif self.editing is not None:
            self.save_edit(text)
        else:
            self.submit(text)
        return True

    def release_queue(self) -> None:
        with self._wake:
            if not self.queue_held or self.gone:
                return
            self.queue_held = False
            self._wake.notify_all()

    def run(self) -> int:
        previous: dict[int, Any] = {}
        undo: list[Callable[[], None]] = [windows_console()]
        self._modes_at_start = self._terminal_modes()
        if threading.current_thread() is threading.main_thread():
            previous[signal.SIGINT] = signal.signal(signal.SIGINT, self._on_sigint)
            for name in _ENDS:
                number = getattr(signal, name, None)
                if number is not None and signal.getsignal(number) is signal.SIG_DFL:   # nohup's choice stays
                    previous[number] = signal.signal(number, self._on_end)
            undo.append(self._listen_to_signals())
        code = 0
        try:
            # Everything after the SIGINT handler is installed runs inside this try, so
            # Ctrl+C or an error during start-up (the catalog, a slow /where) still
            # restores the handler and prints the resume hint (H223/H235 review M2).
            self.load_catalog()
            self.install_readline()
            self._worker = threading.Thread(target=self._work, name="nerva-chat-turns", daemon=True)
            self._worker.start()
            threading.Thread(target=self._poll_battery, name="nerva-chat-battery", daemon=True).start()
            newline = "Alt+Enter newline" if self.editor() in ("own", "readline") else "\\ and Enter newline"
            skin = self._active_custom_skin()
            title = (
                self._paint_skin(skin.branding["product_name"], skin.colors["banner_title"])
                if skin is not None
                else "Nerva chat"
            )
            self.say(f"{title}. Enter sends · {newline} · Ctrl+C clears / stops / exits · "
                     "/keys for the rest")
            if self.skills:
                self.say("preload skills: " + ", ".join(self.skills) + " (/preload clear)")
            if self.asked_model or self.asked_provider:
                from .nerva import _plain

                asked = ":".join(filter(None, (self.asked_provider, self.asked_model)))
                self.say(f"every message from this terminal asks for {_plain(asked, 200)}; /model default ends that")
            with contextlib.suppress(Exception):      # where it runs: never a reason not to start
                for line in self.where_lines():
                    self.say(line)
            crashed = self.offer_left_open()
            self._note_open()
            if not self.go_on_reading(wait=crashed):
                self.show_cut_off()
                self.offer_approvals()
            self.send_startup()
            while not self.stopped:
                try:
                    if not self.step():
                        break
                except KeyboardInterrupt:      # Ctrl+C outside the prompt (an HTTP call, a menu)
                    self.on_ctrl_c("")
        except KeyboardInterrupt:              # Ctrl+C before the prompt was ever shown
            code = 130
        except _Ended as end:                  # the hub goes on with a running reply; -r reads it on
            code = 128 + end.args[0]
        except Exception as exc:  # noqa: BLE001 — H223: a client bug ends the chat, never the terminal
            from .nerva import _plain

            code = 1
            self.say(f"the chat stopped on an internal error ({_plain(type(exc).__name__, 60)}: "
                     f"{_plain(exc, 160)}); the conversation is kept on the hub")
        finally:
            self._leaving = True
            with self._wake:
                self.stopped = True
                dropped = sum(1 for item in self.queue if item.reattach is None)
                self._wake.notify_all()
            if dropped:
                self.say(f"{dropped} queued message(s) were not sent")
            if code in (0, 130) and self.open_file is not None:      # closed, not cut off
                from .open_chats import forget

                self.open_file.close()
                self.open_file = None
                forget(self.told)              # one that was not named waits for the next start
            if self._ed is not None:
                if code not in (0, 130):       # what ended it may have come while the terminal was given back
                    self._ed.rest()
                self.talk.close()
            if self._pictures is not None:
                shutil.rmtree(self._pictures, ignore_errors=True)
            self.say_resume_hint()
            for step in undo:
                step()
            for number, handler in previous.items():
                signal.signal(number, handler)
        return code

    def _on_end(self, signum, frame) -> None:
        if not self._leaving:
            self._told_to_end = signum
            raise _Ended(signum)

    def _terminal_modes(self, put_back: Any = None) -> Any:
        """How the terminal reads keys; with *put_back*, set it to that. None where there is none."""
        try:
            import termios
        except ImportError:                            # Windows
            return None
        try:
            fd = self.ctx.inp.fileno()
            if put_back is not None:
                termios.tcsetattr(fd, termios.TCSANOW, put_back)
            return termios.tcgetattr(fd)
        except (OSError, ValueError, AttributeError, termios.error):
            return None

    def _terminal_gone(self) -> bool:
        """The input ended because the terminal did: it was one, and it does not answer any more."""
        return self._modes_at_start is not None and self._terminal_modes() is None

    def _on_wake(self, signum, frame) -> None:
        if self._told_to_end and not self._leaving:
            raise _Ended(self._told_to_end)

    def _listen_to_signals(self) -> Callable[[], None]:
        """A signal can reach another thread of this program: Python then keeps it for the main
        one, which waits for the next key and learns of it only there. And the line editor drops
        what a handler raises while it calls back into this client. So each signal also comes
        through a pipe, whose reader wakes the main thread (SIGURG, which nothing else here uses,
        and which does nothing by itself). A main thread that is not free then, such as libedit's
        endless reading of a closed terminal, is not waited for. Gives back what ends this."""
        if not hasattr(signal, "pthread_kill") or not hasattr(signal, "SIGURG"):
            return lambda: None                        # Windows wakes the reading of its console itself
        keyboard = threading.get_ident()
        ends = {int(getattr(signal, name)) for name in _ENDS if hasattr(signal, name)}
        reads, writes = os.pipe()
        os.set_blocking(writes, False)

        def wake() -> None:
            with os.fdopen(reads, "rb", buffering=0) as pipe:
                while numbers := pipe.read(64):
                    if set(numbers) <= {signal.SIGURG}:
                        continue
                    for wait in (0.05, 0.3):
                        time.sleep(wait)
                        if not self._leaving:
                            signal.pthread_kill(keyboard, signal.SIGURG)
                    told = ends.intersection(numbers)
                    if not told or self._leaving:
                        continue
                    self._told_to_end = max(told)
                    for _ in range(15):
                        time.sleep(0.2)
                        if self._leaving:
                            return
                        signal.pthread_kill(keyboard, signal.SIGURG)
                    if self._ed is not None:
                        self._ed.rest()
                    self._terminal_modes(self._modes_at_start)
                    self.say_resume_hint()
                    os._exit(128 + self._told_to_end)

        before = signal.signal(signal.SIGURG, self._on_wake)
        wakeup = signal.set_wakeup_fd(writes, warn_on_full_buffer=False)
        threading.Thread(target=wake, name="nerva-chat-signals", daemon=True).start()

        def end() -> None:
            signal.set_wakeup_fd(wakeup)
            os.close(writes)
            signal.signal(signal.SIGURG, before)
        return end

    def start_with(self, message: str | None = None, images: Iterable[str] = (),
                   clipboard_image: bool = False) -> bool:
        """H223 — what ``nerva chat -i MESSAGE [--image PATH] [--clipboard-image]`` sends
        first; False (said why) when an image cannot be attached."""
        before = len(self.staged_images)
        wanted = list(images)
        for path in wanted:
            self.stage_image(path)
        if len(self.staged_images) - before != len(wanted):
            return False
        self.staged_clipboard = self.staged_clipboard or clipboard_image
        if message is not None and message.strip():
            self._startup = Outgoing(message)
        elif self.staged_images or self.staged_clipboard:
            self.say("the image(s) go with your first message")
        return True

    def send_startup(self) -> None:
        if self._startup is not None:
            message, self._startup = self._startup.message, None
            self.say(f"> {card_safe_line(message)}")
            self.submit(message)

    def say_resume_hint(self) -> None:
        """H223 — how to come back to this conversation (the hub keeps it)."""
        with self._lock:
            session = None if self.gone else self.session_id or self._named
        if isinstance(session, str) and _SESSION_ID.match(session):
            self.say(f"resume this conversation: nerva chat -i -r {session}")


def _unsent(waiting: int) -> str:
    return (f". {waiting} message(s) typed after a running turn were not sent; press Up to find them"
            if waiting else "")


def _hub_name(ctx: Any) -> str:
    """The hub this chat talks to: a named local profile keeps its name when its port changes."""
    from agents.core.env_config import resolve_spellings

    profile = (resolve_spellings(ctx.environ, "JARVIS_PROFILE")[0] or "").strip()
    return f"profile {profile}" if profile else str(getattr(ctx.client(), "base_url", ""))


def windows_console() -> Callable[[], None]:
    """Let the console of Windows understand the line clearing this chat writes, and give back
    what puts it as it was. Elsewhere, and where the output is no console, there is nothing to do."""
    if os.name != "nt":
        return lambda: None
    import ctypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel.GetStdHandle.argtypes, kernel.GetStdHandle.restype = (ctypes.c_uint32,), ctypes.c_void_p
    kernel.GetConsoleMode.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))
    kernel.SetConsoleMode.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    handle, mode = kernel.GetStdHandle(-11 & 0xFFFFFFFF), ctypes.c_uint32()
    if not kernel.GetConsoleMode(handle, ctypes.byref(mode)):
        return lambda: None
    kernel.SetConsoleMode(handle, mode.value | 0x0001 | 0x0004)     # processed output, terminal sequences
    return lambda: kernel.SetConsoleMode(handle, mode.value) and None


class AnswerFeed:
    """H223 — a streamed answer, drawn a whole line at a time so the open prompt is
    redrawn under it (never mid-word): a line is drawn at its newline, or at the last
    space once it is as wide as the terminal (display width: wide CJK characters count
    two, combining marks none).

    Text is stripped (``_answer_text``: control, escape, bidi and zero-width characters)
    *before* it is wrapped, so a cut never lands inside an escape sequence (review m2):
    the raw text from the last ESC on is held back until its line ends, so an escape
    split across two tokens is still removed whole. Work is linear in the text: lines
    are split once and a long line is cut by index, never re-sliced per cut (review m3).
    A held-back escape tail longer than ESCAPE_HOLD is let go (stripped like the rest)."""

    ESCAPE_HOLD = 512

    def __init__(self, draw: Callable[[str], None], width: int | None = None) -> None:
        self._draw = draw
        self._width = max(20, width or shutil.get_terminal_size((100, 24)).columns - 1)
        self._buffer = ""
        self.drew = False

    def feed(self, text: str) -> None:
        from .nerva import _answer_text

        *complete, self._buffer = (self._buffer + text).split("\n")
        for line in complete:
            self._emit(_answer_text(line))
        raw = self._buffer
        hold = len(raw)
        last = raw.rfind("\x1b")
        if last != -1 and len(raw) - last <= self.ESCAPE_HOLD:
            from .nerva import _ANSWER_ESCAPE

            match = _ANSWER_ESCAPE.match(raw, last)
            if match is None or match.end() == len(raw):     # possibly still open
                hold = last
        clean = _answer_text(raw[:hold])
        if display_width(clean) < self._width:
            return
        self._buffer = self._wrap(clean) + raw[hold:]

    def _wrap(self, clean: str) -> str:
        """Draw every full-width piece of *clean* (already stripped); the rest."""
        start = 0
        while True:
            cut = _wrap_point(clean, start, self._width)
            if cut is None:
                return clean[start:]
            self._emit(clean[start:cut])
            start = cut
            while start < len(clean) and clean[start] == " ":
                start += 1

    def flush(self) -> None:
        if self._buffer:
            from .nerva import _answer_text

            rest = self._wrap(_answer_text(self._buffer))
            if rest:
                self._emit(rest)
            self._buffer = ""

    def close(self) -> bool:
        """Draw what is left; whether anything was drawn at all."""
        self.flush()
        return self.drew

    def _emit(self, line: str) -> None:
        self.drew = True
        self._draw(line)


def _char_width(char: str) -> int:
    import unicodedata

    if unicodedata.combining(char) or unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def display_width(text: str) -> int:
    """Columns *text* takes on a terminal (wcwidth-like, stdlib only)."""
    return sum(_char_width(char) for char in text)


def _wrap_point(text: str, start: int, width: int) -> int | None:
    """Where to cut text[start:] so the piece fits *width* columns: after the last space
    that fits, else at the width; None when the rest already fits."""
    used, index, space = 0, start, None
    while index < len(text):
        used += _char_width(text[index])
        if used > width:
            if space is not None and space > start:
                return space
            return max(index, start + 1)
        if text[index] == " ":
            space = index
        index += 1
    return None


#: H003 — what the hub's tool events (``agents.core.agent_runtime``, cut to the trail's live
#: fields) say about a call. Any other event says nothing a person waits for.
_TOOL_STATES = {
    "tool_requested": "asked", "tool_started": "running", "tool_heartbeat": "running",
    "tool_result": "done", "tool_failed": "failed",
    "tool_loop_repeated": "stopped", "tool_loop_failing": "stopped", "tool_cap_reached": "stopped",
}
_TOOL_MARKS = {"running": "⋯", "done": "✓", "failed": "✗", "waiting": "!", "stopped": "■"}
#: Words for the states whose reason is a name inside the hub.
_TOOL_WORDS = {
    "approval_required": "needs your approval", "tool_loop_repeated": "stopped: the same call again and again",
    "tool_loop_failing": "stopped: it kept failing", "tool_cap_reached": "stopped: called too often in this turn",
}
#: A call that is still out says so after this many seconds, then each time twice as long has gone by.
TOOL_STILL_SECONDS = 10.0


def status_line(status: Any) -> str | None:
    """One line about what the hub does before there is an answer (H412): a compaction and how
    it ended, a page it reads."""
    from .chat_prompts import card_safe

    text = card_safe(status.get("text"))[:300] if isinstance(status, dict) else ""
    done = bool(text) and status.get("phase") == "done"
    if not text or (done and status.get("kind") != "compaction"):
        return None
    return f"  {'⋯' if not done else '✗' if status.get('outcome') in ('aborted', 'refused') else '✓'} {text}"


class ToolTrail:
    """H003 — the tools of one turn as they run: a line when a call starts, one when it ends, and
    now and then one that says how long a slow call has been out. The names are the hub's, made
    card-safe and bounded; the hub sends no argument and no result here."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        *,
        skin: Any = None,
        paint: Callable[[str, str], str] | None = None,
    ) -> None:
        self._clock = clock
        self._skin = skin
        self._paint = paint
        #: call → [its state, when it started, when to say again that it is still out]
        self._calls: dict[str, list[Any]] = {}

    def _format(self, state: str, tool: str, detail: str = "") -> str:
        mark = _TOOL_MARKS[state]
        if self._skin is None:
            return f"  {mark} {tool}" + (f" ({detail})" if detail else "")
        paint = self._paint or (lambda text, _hex: text)
        colors = self._skin.colors
        emoji = self._skin.tool_emojis.get(tool) or self._skin.tool_emojis.get("default", "•")
        state_slot = {
            "running": "spinner",
            "done": "ui_ok",
            "failed": "ui_error",
            "waiting": "ui_warn",
            "stopped": "ui_warn",
        }.get(state, "accent")
        prefix = paint(self._skin.tool_prefix, colors["tool_prefix"])
        painted_mark = paint(mark, colors[state_slot])
        label = paint(f"{emoji} {tool}", colors["ui_label"])
        suffix = f" {paint(f'({detail})', colors['muted'])}" if detail else ""
        return f"  {prefix} {painted_mark} {label}{suffix}"

    def line(self, event: Any) -> str | None:
        """What to draw for a stream ``tool`` event; None when it says nothing new."""
        from .chat_prompts import card_safe

        if not isinstance(event, dict):
            return None
        kind = event.get("event")
        state = _TOOL_STATES.get(kind) if isinstance(kind, str) else None
        tool = card_safe(event.get("tool"))[:60]
        if state in (None, "asked") or not tool:
            return None
        status = card_safe(event.get("status"))[:60]
        if kind == "tool_failed" and status == "approval_required":
            state = "waiting"
        key, now = str(event.get("call_id") or tool), self._clock()
        call = self._calls.get(key)
        if state == "running":
            if call is None or (call[0] != "running" and kind == "tool_started"):   # a name used again
                self._calls[key] = ["running", now, TOOL_STILL_SECONDS]
                return self._format(state, tool)
            if call[0] != "running" or now - call[1] < call[2]:
                return None
            call[2] = 2 * (now - call[1])
            return self._format(state, tool, f"no result yet, {_spent(now - call[1])}")
        if call is not None and call[0] == state:
            return None
        began = call[1] if call is not None and call[0] == "running" else now
        self._calls[key] = [state, now, 0.0]
        why = _TOOL_WORDS.get(kind if state == "stopped" else status, status)
        took = f", {_spent(now - began)}" if now - began >= TOOL_STILL_SECONDS else ""
        return self._format(state, tool, f"{why}{took}" if why else "")


def _spent(seconds: float) -> str:
    whole = int(seconds)
    return f"{whole} s" if whole < 60 else f"{whole // 60} min {whole % 60} s"


def card_safe_line(text: str, width: int = 120) -> str:
    from .chat_prompts import card_safe

    line = card_safe(text)
    return line if len(line) <= width else line[: width - 1] + "…"


def _accepts(function: Any, name: str) -> bool:
    """Whether *function* takes the keyword *name* (a test's fake client may not)."""
    import inspect

    try:
        parameters = inspect.signature(function).parameters
    except (TypeError, ValueError):
        return False
    return name in parameters or any(p.kind is p.VAR_KEYWORD for p in parameters.values())


def _getpass(ctx) -> Callable[[str], str]:
    import getpass

    return lambda prompt: getpass.getpass(prompt, stream=ctx.err)


def load_terminal(ctx: Any) -> Any:
    """The terminal for this client's own editor; None where it cannot draw or is not wanted."""
    from agents.core.env_config import resolve_spellings

    from .line_editor import open_terminal

    if (resolve_spellings(ctx.environ, EDITOR_ENV)[0] or "").strip().lower() == "readline":
        return None
    from .nerva import _is_tty

    out = ctx.err if _is_tty(ctx.err) else ctx.out     # the notes may be kept in a file
    return open_terminal(ctx.inp, out, term=str(ctx.environ.get("TERM") or ""))


def load_readline() -> Any:
    """The readline module, or None where there is none (Windows without pyreadline)."""
    try:
        import readline
    except ImportError:
        return None
    return readline
