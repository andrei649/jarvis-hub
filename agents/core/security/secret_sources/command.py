"""The owner's password manager on this machine, asked through its own program.

This is a resolver, never a way to run a command. What can be started is a closed table
(:data:`ADAPTERS`) plus the adapters the owner approved: each fixes the program's name and
the whole argument list, and a reference only fills in named values, each one argument of
its own. There is no shell. The program runs with a small fixed environment and a time
limit, at most :data:`MAX_OUTPUT_BYTES` of its output are read, and what it writes to its
error stream is discarded, so a diagnostic cannot carry a value into a log.

An extension (:func:`parse_extension`) is data, not code: the same shape read from a JSON
file. It is used only while the owner's approval matches it: the approval records the
description's digest and the SHA-256 of the program, and a program that changed since is
refused until it is approved again.

What an extension's program is given is checked as well as its name. A reference supplies an
entry's *name* (:func:`_entry_name`): never a path, a file, the name of a program on this
machine or shell text. The words of the description itself (its fixed arguments and accepted
values, :func:`_plain_word`) may be a data file's path, but not shell text, not the path of a
program or script, and not an interpreter; a word that is only *called* like a program has to
be listed as such (``not_programs``), so the owner reads it before approving. The program runs
in an empty folder, so a relative name finds nothing. :data:`_NEVER` refuses well-known
shells, interpreters, launchers and network tools as the program itself; no list of names is
complete. What the approved program does with the words the owner approved cannot be known
here: the owner's reading of ``check-extension`` decides that.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import signal
import stat
import subprocess  # nosec B404 - fixed argv from a closed table or an owner-approved one, never a shell
import tempfile
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .base import ErrorKind, FetchResult, valid_env_name

MAX_OUTPUT_BYTES = 64 * 1024
MAX_PARAMETER = 512
MAX_EXTENSION_BYTES = 16 * 1024
MAX_PROGRAM_BYTES = 512 * 1024 * 1024
STDIN = "stdin"

_ID = re.compile(r"[a-z][a-z0-9-]{1,31}")
_PROGRAM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")
_LITERAL = re.compile(r"[A-Za-z0-9_./:=@+-]{1,128}")
_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
_TOKEN_ENV = re.compile(r"[A-Z][A-Z0-9_]{0,47}(?:TOKEN|SESSION|PASSWORD|KEY|SECRET)")
#: What a reference may give an extension: words, and what separates them in an entry's name.
_ENTRY = re.compile(r"[^\W_][\w .@:+/-]*")
#: What a description may list as an accepted value: the same, or a data file's whole path.
_LISTED = re.compile(r"/?[^\W_][\w .@:+/-]*")
#: Words a shell itself understands and that start the next one.
_SHELL_WORDS = frozenset({"exec", "eval", "command", "builtin", "source", "trap", "coproc", "time", "noglob", "nocorrect"})
#: Programs that run the text or the file they are given as code.
_INTERPRETERS = (
    r"(?:ba|z|da|k|fi|c|tc|a|mk|pdk|ya|po)?sh|elvish|nu|xonsh|busybox|toybox|cmd|powershell|pwsh|wscript|cscript|mshta"
    r"|rundll32|regsvr32|msbuild|python.*|pypy.*|ipython.*|perl.*|ruby.*|irb|node.*|nodejs|deno|bun|tsx|ts-node|php.*"
    r"|lua.*|tclsh.*|wish.*|java|jshell|groovy|scala|kotlin|clojure|osascript|rscript|julia|octave.*|ghci?|runghc|erl"
    r"|escript|elixir|iex|guile.*|racket|sbcl|clisp|m4|[gmn]?awk|sed|expect|gdb|lldb|dotnet|mono")
#: Programs whose arguments are themselves programs, or that reach the network for anyone.
_LAUNCHERS = (
    r"npx|npm|pnpm|yarn|uvx?|pipx?.*|poetry|conda|mamba|go|cargo|rustup|gem|bundle|mvn|gradle|nix.*|guix|flatpak|env"
    r"|xargs|parallel|find|fd|g?make|ninja|cmake|git|hg|svn|ssh|ssh-agent|sshpass|scp|sftp|rsync|curl|wget.*|aria2c|ftp"
    r"|tftp|lynx|w3m|nc|ncat|netcat|socat|telnet|openssl|sudo|su|doas|pkexec|runuser|setpriv|capsh|sg|newgrp|login"
    r"|setsid|nohup|timeout|time|nice|ionice|chrt|taskset|prlimit|uclampset|choom|coresched|stdbuf|unbuffer|rlwrap|script"
    r"|screen|tmux|dtach|abduco|flock|setarch|linux(?:32|64)|i[3-6]86|x86_64|uname26|unshare|nsenter|chroot|pivot_root"
    r"|switch_root|runcon|proot|fakeroot.*|fakechroot|faketime|bwrap|firejail|dbus-run-session|dbus-launch|xvfb-run|xinit"
    r"|startx|docker.*|podman.*|nerdctl|ctr|runc|crun|lxc.*|kubectl|vagrant|qemu.*|wine.*|systemd-.*|systemctl|service"
    r"|launchctl|start-stop-daemon|run-parts|supervis.*|daemonize|cron.*|at|atd|batch|watch|entr|inotifywait|logsave"
    r"|strace|ltrace|valgrind.*|perf|catchsegv|ld|ld[.-].*so.*|ld-linux.*|ld-musl.*|vim?|n?vim|view|ex|emacs.*|nano|ed"
    r"|less|more|most|man|info|cat|dd|tee|cp|mv|rm|ln|chmod|chown|install|bsdtar|g?tar|cpio|zip|7z.*|split|csplit|sort"
    r"|open|xdg-open|gtk-launch|gio|start|explorer|forfiles|schtasks|wsl|wmic|msiexec|certutil|bitsadmin|conhost"
    r"|sqlite3|psql|mysql|mongosh?|apt.*|dpkg|dnf|yum|rpm|pacman|apk|brew|shutdown|reboot|poweroff|halt|init|telinit")
_CODE = re.compile(_INTERPRETERS, re.IGNORECASE)
_NEVER = re.compile(f"{_INTERPRETERS}|{_LAUNCHERS}", re.IGNORECASE)
_CODE_FLAGS = frozenset({"-c", "-e", "/c", "/k", "--eval", "--exec", "--command", "-command", "-encodedcommand",
                         "-exec", "--run", "--shell"})
_BASE_ENV = ("PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "TMPDIR", "TEMP", "LANG", "LC_ALL",
             "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR")


@dataclass(frozen=True)
class Adapter:
    id: str
    label: str
    program: str
    argv: tuple[str, ...]
    #: name -> the values it accepts; empty accepts any single-line text.
    params: dict[str, tuple[str, ...]]
    defaults: dict[str, str] = field(default_factory=dict)
    #: Where the stored unlock value goes: ``stdin``, a variable name, or nowhere.
    token: str | None = None
    environment: tuple[str, ...] = ()
    #: Exit codes that mean "no such entry". Any other failure is a refusal.
    missing_exits: tuple[int, ...] = ()
    first_line: bool = False
    #: Parameters that are a file's absolute path (the program does not run in the hub's folder).
    paths: tuple[str, ...] = ()
    #: Described by the owner, not by this module: its free values are entry names only.
    extension: bool = False
    #: Words of an extension's description that are called like a program and are not one.
    not_programs: tuple[str, ...] = ()


ADAPTERS: dict[str, Adapter] = {a.id: a for a in (
    Adapter("bitwarden-cli", "Bitwarden or Vaultwarden password manager (bw)", "bw",
            ("--nointeraction", "get", "{object}", "{item}"),
            {"item": (), "object": ("password", "notes", "username")}, {"object": "password"},
            token="BW_SESSION", environment=("BITWARDENCLI_APPDATA_DIR",)),  # nosec B106 - a variable's name
    Adapter("keepassxc", "KeePassXC database (keepassxc-cli)", "keepassxc-cli",
            ("show", "--quiet", "--show-protected", "--attributes", "{attribute}", "{database}", "{entry}"),
            {"database": (), "entry": (), "attribute": ()}, {"attribute": "Password"},
            token=STDIN, paths=("database",)),
    Adapter("pass", "pass, the standard Unix password manager", "pass", ("show", "{entry}"),
            {"entry": ()}, environment=("GNUPGHOME", "PASSWORD_STORE_DIR"), missing_exits=(1,), first_line=True),
    Adapter("secret-service", "GNOME Keyring or KWallet (secret-tool)", "secret-tool",
            ("lookup", "service", "{service}", "username", "{username}"),
            {"service": (), "username": ()}, environment=("DBUS_SESSION_BUS_ADDRESS",), missing_exits=(1,)),
    Adapter("macos-keychain", "macOS Keychain (security)", "security",
            ("find-generic-password", "-w", "-s", "{service}", "-a", "{account}"),
            {"service": (), "account": ()}, missing_exits=(44,)),
)}


# ── references ─────────────────────────────────────────────────────────────────

def _unseen(value: str) -> bool:
    """Whether *value* holds a character that is not shown, or that moves or reorders what is
    shown around it: control, format and direction characters, line and paragraph separators."""
    return any(unicodedata.category(ch).startswith(("C", "Zl", "Zp")) for ch in value)


def _bad_text(value: object) -> bool:
    return not isinstance(value, str) or not value.strip() or len(value) > MAX_PARAMETER or _unseen(value)


def _bad_shown(value: object) -> bool:
    """:func:`_bad_text`, or a gap wide enough to push the rest onto a line of its own: this
    text is read before an approval."""
    return _bad_text(value) or re.search(r"\s\s", str(value)) is not None


def _program_file(text: str) -> bool:
    """Whether *text* is the path of something that can be started: an executable file or a
    script. A relative path is looked up where a program that changes folder would."""
    home = Path(os.path.expanduser("~"))
    for path in ([Path(text)] if os.path.isabs(text) else [home / text, Path(home.anchor or "/") / text]):
        with contextlib.suppress(OSError, ValueError):
            if not path.is_file():
                continue
            if path.suffix.lower() in (".exe", ".com", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi"):
                return True
            if os.name == "posix" and os.access(path, os.X_OK):
                return True
            with path.open("rb") as handle:
                if handle.read(2) == b"#!":
                    return True
    return False


def _entry_name(name: str, value: str) -> None:
    """Refuse a reference's value that an extension could start, open or hand to a shell.
    The message names the parameter and never the value."""
    import shutil

    if not _ENTRY.fullmatch(value) or ".." in value.split("/") or re.match(r"[A-Za-z]:[/\\]", value):
        raise ValueError(f"{name!r} takes an entry's name: letters, digits, spaces and . _ @ : + / - "
                         "starting with a letter or digit, not a path")
    first = value.split()[0]
    if (first in _SHELL_WORDS or shutil.which(first) or shutil.which(value)
            or any(_program_file(part) for part in {value, *re.split(r"[\s:@+]+", value)} if part)):
        raise ValueError(f"{name!r} may not name a program on this machine; an entry that is called like one "
                         "goes into the description's accepted values")


def fill(adapter: Adapter, params: object) -> list[str]:
    """The program's arguments for one reference; ``ValueError`` names the bad parameter."""
    if not isinstance(params, dict) or any(not isinstance(k, str) for k in params):
        raise ValueError("reference parameters must be named values")
    unknown = sorted(set(params) - set(adapter.params))
    if unknown:
        raise ValueError(f"{adapter.id} has no parameter {unknown[0]!r}")
    values = {**adapter.defaults, **params}
    for name, choices in adapter.params.items():
        value = values.get(name)
        if _bad_text(value):
            raise ValueError(f"{adapter.id} needs one line of visible text for {name!r}")
        # A value is an argument, so one that starts like an option would be read as one.
        if str(value).startswith("-") or (os.name == "nt" and str(value).startswith("/")):
            raise ValueError(f"{name!r} may not start like an option")
        if choices and value not in choices:
            raise ValueError(f"{name!r} must be one of {', '.join(choices)}")
        if name in adapter.paths and not os.path.isabs(str(value)):
            raise ValueError(f"{name!r} must be an absolute path")
        if adapter.extension and not choices:
            _entry_name(name, str(value))
    argv = []
    for part in adapter.argv:
        match = _PLACEHOLDER.fullmatch(part)
        argv.append(str(values[match[1]]) if match else part)
    return argv


# ── extensions ─────────────────────────────────────────────────────────────────

def _is_never(program: str, names: re.Pattern = _NEVER) -> bool:
    stem = Path(program).name
    for suffix in (".exe", ".cmd", ".bat", ".com"):
        if stem.lower().endswith(suffix):
            stem = stem[:-len(suffix)]
    return names.fullmatch(stem) is not None


def _plain_word(text: str, listed: frozenset[str], *, here: bool) -> None:
    """Refuse a fixed argument or accepted value of a description (or the part after its ``=``
    or ``:``) that is a program. One that is only called like a program passes when it is in
    *listed*; the programs of this machine are looked up when *here*."""
    import shutil

    parts = [part for part in {text, *re.split(r"[=:]", text)} if part.strip()]
    if any(_program_file(piece) for part in parts for piece in {part, *re.split(r"[\s@+]+", part)} if piece) or any(
            _is_never(part.split()[0], _CODE) for part in parts) or text.lower() in _CODE_FLAGS:
        raise ValueError("an argument or accepted value may not be a program; only the described one is run")
    if text not in listed and any(
            _is_never(first) or first in _SHELL_WORDS or (here and (shutil.which(first) or shutil.which(part)))
            for part in parts for first in part.split()[:1]):
        raise ValueError(f"{text!r} is called like a program; when your password manager takes it as a plain "
                         "word, list it under not_programs")


def parse_extension(value: object, *, here: bool = False) -> Adapter:
    """A checked adapter from the owner's JSON description, or ``ValueError``. *here* also
    looks its words up among this machine's programs: before the approval, not at each use."""
    known = {"version", "id", "label", "program", "argv", "params", "token_env", "missing_exits", "first_line",
             "not_programs"}
    if not isinstance(value, dict) or set(value) - known or value.get("version") != 1:
        raise ValueError("not a version 1 adapter description")
    ident, program, label = value.get("id"), value.get("program"), value.get("label")
    if not isinstance(ident, str) or not _ID.fullmatch(ident) or ident in ADAPTERS:
        raise ValueError("adapter id is malformed or taken")
    if _bad_shown(label) or len(str(label)) > 80:
        raise ValueError("adapter label is malformed")
    if not isinstance(program, str) or not _PROGRAM.fullmatch(program):
        raise ValueError("program must be a plain file name")
    if _is_never(program):
        raise ValueError(f"{program} runs what it is given; it cannot be a password-manager adapter")
    argv, params = value.get("argv"), value.get("params", {})
    if (not isinstance(params, dict) or len(params) > 8
            or any(not _PLACEHOLDER.fullmatch("{" + str(name) + "}") for name in params)
            or any(not isinstance(c, list) or len(c) > 32 or any(_bad_shown(x) for x in c) for c in params.values())):
        raise ValueError("params must map names to lists of accepted values")
    accepted = [x for c in params.values() for x in c]
    if any(not _LISTED.fullmatch(x) for x in accepted):
        raise ValueError("an accepted value is letters, digits, spaces and . _ @ : + / -, starting with a letter, "
                         "a digit or, for a data file, /")
    listed = value.get("not_programs", [])
    if not isinstance(listed, list) or any(not isinstance(x, str) for x in listed) or len(set(listed)) != len(listed):
        raise ValueError("not_programs must list words")
    if not isinstance(argv, list) or not 1 <= len(argv) <= 24:
        raise ValueError("argv must list 1 to 24 arguments")
    used = []
    for part in argv:
        match = _PLACEHOLDER.fullmatch(part) if isinstance(part, str) else None
        if match:
            used.append(match[1])
        elif not isinstance(part, str) or not _LITERAL.fullmatch(part) or part.lower() in _CODE_FLAGS:
            raise ValueError("each argument is a plain word or one {parameter}")
    if sorted(used) != sorted(params):
        raise ValueError("argv must use each declared parameter exactly once")
    words = [part for part in argv if not _PLACEHOLDER.fullmatch(part)] + accepted
    if not set(listed) <= set(words):
        raise ValueError("not_programs may only list the description's own arguments and accepted values")
    for word in words:
        _plain_word(word, frozenset(listed), here=here)
    token = value.get("token_env")
    if token is not None and (not isinstance(token, str) or not _TOKEN_ENV.fullmatch(token)):
        raise ValueError("token_env must be the program's own token variable")
    exits = value.get("missing_exits", [])
    if not isinstance(exits, list) or len(exits) > 8 or any(type(x) is not int or not 1 <= x <= 255 for x in exits):
        raise ValueError("missing_exits must list exit codes")
    if type(value.get("first_line", False)) is not bool:
        raise ValueError("first_line must be true or false")
    return Adapter(ident, str(label), program, tuple(argv), {k: tuple(v) for k, v in params.items()},
                   token=token, not_programs=tuple(listed), missing_exits=tuple(exits), first_line=value.get("first_line", False),
                   extension=True)


def load_extension(path: str | Path) -> dict:
    """Read an adapter description from disk. It is checked, and nothing is approved."""
    with Path(path).open("rb") as handle:
        raw = handle.read(MAX_EXTENSION_BYTES + 1)
    if len(raw) > MAX_EXTENSION_BYTES:
        raise ValueError("adapter description is too large")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ValueError("adapter description is not JSON") from None
    parse_extension(value, here=True)
    return value


def program_digest(path: str | Path) -> str:
    digest = hashlib.sha256()
    total = 0
    with Path(path).open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_PROGRAM_BYTES:
                raise ValueError("program is too large to check")
            digest.update(chunk)
    return digest.hexdigest()


def approval_digest(description: dict, program_path: str, program_sha256: str) -> str:
    """What the owner approves: this description, run by this exact program."""
    text = json.dumps([description, program_path, program_sha256], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ── the program ────────────────────────────────────────────────────────────────

def find_program(adapter: Adapter, path: str = "") -> str | None:
    """The adapter's program as an absolute path, or None. Only a file with the adapter's
    own program name counts, wherever a link to it leads it may not be an interpreter, and
    one that every account on the machine can replace is not used."""
    import shutil

    candidate = path or shutil.which(adapter.program)
    if not candidate or not os.path.isabs(candidate):
        return None
    found = Path(candidate)
    stem = found.name.lower()
    # Not a .cmd or .bat file: Windows starts those through its command shell.
    if stem not in {adapter.program.lower(), adapter.program.lower() + ".exe"}:
        return None
    try:
        real = found.resolve(strict=True)
        mode = real.stat().st_mode
    except OSError:
        return None
    if not stat.S_ISREG(mode) or not os.access(real, os.X_OK) or _is_never(real.name):
        return None
    if os.name == "posix" and mode & stat.S_IWOTH:
        return None
    return str(found)


Runner = Callable[..., tuple[int, bytes]]


def run_bounded(argv: list[str], *, env: dict[str, str], stdin: bytes | None, timeout: float) -> tuple[int, bytes]:
    """Run *argv* once, in an empty folder: ``(exit code, output)``. ``TimeoutError`` when it
    is late and ``ValueError`` when it writes too much; the program is stopped in both cases."""
    with tempfile.TemporaryDirectory(prefix="nerva-ask-", ignore_cleanup_errors=True) as empty:
        return _run_in(empty, argv, env=env, stdin=stdin, timeout=timeout)


def _run_in(folder: str, argv: list[str], *, env: dict[str, str], stdin: bytes | None,
            timeout: float) -> tuple[int, bytes]:
    proc = subprocess.Popen(  # nosec B603 - see the module docstring
        argv, cwd=folder, env=env, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=os.name == "posix")
    chunks: list[bytes] = []

    def read() -> None:
        size = 0
        while size <= MAX_OUTPUT_BYTES and (chunk := proc.stdout.read1(16 * 1024)):
            chunks.append(chunk)
            size += len(chunk)

    reader = threading.Thread(target=read, name="secret-command-read", daemon=True)
    deadline = time.monotonic() + timeout
    ended = False
    try:
        reader.start()
        if stdin is not None:
            try:
                proc.stdin.write(stdin)      # a few bytes: far below any pipe's size
                proc.stdin.close()
            except OSError:                  # it ended without reading: its exit code says why
                pass
        reader.join(max(0.0, deadline - time.monotonic()))
        if reader.is_alive():
            raise TimeoutError
        if sum(map(len, chunks)) > MAX_OUTPUT_BYTES:
            raise ValueError("program output exceeded the size limit")
        try:
            code = proc.wait(max(0.05, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise TimeoutError from None
        ended = True
        return code, b"".join(chunks)
    finally:
        if not ended:
            _stop(proc)
        reader.join(1.0)
        if not reader.is_alive():
            proc.stdout.close()


def _stop(proc: subprocess.Popen) -> None:
    """End the program and, on POSIX, everything it started in its own session."""
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError):
        pass                                 # it ended by itself
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(2.0)


def _environment(adapter: Adapter, token: str | None) -> dict[str, str]:
    env = {name: os.environ[name] for name in (*_BASE_ENV, *adapter.environment) if name in os.environ}
    env["NO_COLOR"] = "1"
    if token and adapter.token and adapter.token != STDIN:
        env[adapter.token] = token
    from agents.core.security import program_door

    return program_door.environment(env, "secret-source")


def adapter_for(cfg: dict, ident: object) -> tuple[Adapter, str]:
    """``(adapter, pinned program path)`` for an id this configuration may use. A built-in
    adapter, or an extension whose approval still matches it; ``PermissionError`` when the
    approval does not, ``KeyError`` when there is no such adapter."""
    built_in = ADAPTERS.get(str(ident))
    if built_in is not None:
        return built_in, str((cfg.get("programs") or {}).get(built_in.id) or "")
    row = (cfg.get("extensions") or {})[str(ident)]
    adapter = parse_extension(row["description"])
    path = str(row.get("program_path") or "")
    if adapter.id != str(ident) or not path or not os.path.isabs(path):
        raise PermissionError("the approval is malformed")
    sha256 = program_digest(path)
    if row.get("approved") != approval_digest(row["description"], path, sha256):
        raise PermissionError("the adapter or its program changed since it was approved")
    return adapter, path


def fetch(cfg: dict, tokens: dict[str, str], run: Runner = run_bounded) -> FetchResult:
    result = FetchResult()
    refs = cfg.get("env")
    if not isinstance(refs, dict) or not refs:
        result.error, result.error_kind = "command references are missing", ErrorKind.NOT_CONFIGURED
        return result
    try:
        budget = min(max(float(cfg.get("timeout_seconds", 10)), 0.1), 30.0)
    except (TypeError, ValueError):
        budget = 10.0
    deadline = time.monotonic() + budget
    for name in sorted(refs):
        value, error = _read_one(cfg, refs[name], tokens, run, deadline - time.monotonic())
        if error is not None or not valid_env_name(name):
            result.name_errors[name] = error or ErrorKind.REF_INVALID
        else:
            result.secrets[name] = value
    return result


def _read_one(cfg: dict, ref: object, tokens: dict[str, str], run: Runner,
              remaining: float) -> tuple[str, ErrorKind | None]:
    if not isinstance(ref, dict):
        return "", ErrorKind.REF_INVALID
    try:
        adapter, path = adapter_for(cfg, ref.get("adapter"))
        arguments = fill(adapter, ref.get("params"))
    except PermissionError:
        return "", ErrorKind.REFUSED
    except FileNotFoundError:
        return "", ErrorKind.BINARY_MISSING
    except (KeyError, TypeError, ValueError, OSError):
        return "", ErrorKind.REF_INVALID
    program = find_program(adapter, path)
    if program is None:
        return "", ErrorKind.BINARY_MISSING
    token = tokens.get(adapter.id)
    if adapter.token and not token:
        return "", ErrorKind.NOT_CONFIGURED
    if remaining <= 0:
        return "", ErrorKind.TIMEOUT
    try:
        code, output = run([program, *arguments], env=_environment(adapter, token), timeout=remaining,
                           stdin=(token + "\n").encode("utf-8") if adapter.token == STDIN else None)
    except TimeoutError:
        return "", ErrorKind.TIMEOUT
    except (OSError, ValueError):
        return "", ErrorKind.INTERNAL
    if code != 0:
        # The error text was discarded, so a locked or signed-out manager and one that
        # refuses look alike. Both mean the value may not be used.
        return "", ErrorKind.MISSING if code in adapter.missing_exits else ErrorKind.AUTH_FAILED
    try:
        text = output.decode("utf-8")
    except UnicodeDecodeError:
        return "", ErrorKind.INTERNAL
    text = text.split("\n", 1)[0].rstrip("\r") if adapter.first_line else text.rstrip("\r\n")
    return (text, None) if text.strip() else ("", ErrorKind.MISSING)
