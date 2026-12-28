"""H332: does a shell pipeline run the text that is piped into it?

``curl … | bash`` runs a download nobody can read first. ``curl … | python3 parse.py`` hands it
as data to a script anyone can read. The two differ only in the words after the interpreter,
so the words are read here the way a shell splits them (quotes, ``$( )``, joined lines, groups
and loops) and one rule decides, for each command of the pipeline:

* ``critical``: the interpreter is told to run its standard input. No script and no inline
  program is named, or what is named is the pipe itself (``-``, ``/dev/stdin``, ``"$(cat)"``).
* ``high``: a script is named, but whether it is the one that runs cannot be told: an option
  this module does not know stands before it, or its name is a variable or a single word.
* nothing: a script is named by its path, or the program stands on the command line. The
  download is data for it.

A mistake in an option table below therefore costs the owner a review and never refuses a
script that is there to be read. Nothing here runs or opens anything.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

CRITICAL, HIGH = "critical", "high"
#: How far a pipeline is followed. The scan reads its text in pieces that overlap by more.
MAX_PIPELINE = 7_500
_MAX_DEPTH = 4                         # a program in a program in a program


@dataclass
class _Word:
    text: str                          # quotes folded
    end: int


@dataclass
class _Command:
    words: list[_Word]
    end: int
    #: ``|``, ``;`` (or ``&``, ``&&``, ``||``), a line end, a closing mark, a quote that was
    #: opened before the command, or ``""`` where the text stops.
    ended_by: str
    opened: int = 0                    # groups and subshells this command starts
    stdin: str | None = None           # what it reads in place of the pipe: a file, a text in place
    cut: bool = False                  # a quote in it runs on past the part that is read


_PLAIN = re.compile(r"[^\s\\'\"`$|&;()<>#\0]+")
_REDIRECT = re.compile(r"(?:<<<|<<-?|<>|>>|>\||<|>)(?:&\s?[\d-]?)?")
_JOINED_LINE = re.compile(r"[\\`^][ \t]*\r?\n")
_PLACEHOLDER = re.compile(r"<[A-Za-z][\w -]{0,40}>(?=/)")          # python3 <skill-dir>/scripts/x.py
_VARIABLE = re.compile(r"\$\{[^{}\n]{0,200}\}|\$(?:\w{1,60}|[@*#?!-])")


class _Reader:
    """Splits text into commands, each character once: a quote or a bracket that is not closed
    is looked for one time only."""

    def __init__(self, text: str, stop: int):
        self.text, self.stop = text, stop
        self.unclosed: set[str] = set()

    def _close(self, at: int, mark: str) -> int:
        """Where what opens at ``at`` ends (after its closing mark), or -1."""
        if mark in self.unclosed:
            return -1
        if mark in ("'", "`", "\\'", '\\"'):
            found = self.text.find(mark, at + len(mark), self.stop)
            end = found + len(mark) if found >= 0 else -1
        else:
            end = self._balanced(at, mark)
        if end < 0:
            self.unclosed.add(mark)
        return end

    def _balanced(self, at: int, mark: str) -> int:
        """The end of ``"…"`` or ``(…)``, whatever stands inside them."""
        text, open_marks = self.text, [mark]
        at += 1
        while at < self.stop:
            char = text[at]
            top = open_marks[-1]
            if char == "\\":
                at += 1
            elif char == '"':
                if top == '"':
                    open_marks.pop()
                else:
                    open_marks.append('"')
            elif char == "'" and top != '"':
                at = text.find("'", at + 1, self.stop)
                if at < 0:
                    return -1
            elif char == "(" and (top != '"' or text[at - 1] == "$"):
                open_marks.append("(")
            elif char == ")" and top == "(":
                open_marks.pop()
            at += 1
            if not open_marks:
                return at
        return -1

    def command(self, at: int) -> _Command:
        text, stop = self.text, self.stop
        words: list[_Word] = []
        part: list[str] | None = None          # the word being read
        dropped = ""                           # the sign of a redirect: the next word is where it goes
        opened, stdin, cut = 0, None, False

        def flush(end: int) -> None:
            nonlocal part, dropped, stdin
            if part is not None:
                if not dropped:
                    words.append(_Word("".join(part), end))
                elif dropped[0] == "<":
                    stdin = "".join(part)
                part, dropped = None, ""

        def done(end: int, by: str) -> _Command:
            flush(at)
            return _Command(words, end, by, opened, stdin, cut)

        while at < stop:
            char = text[at]
            if char == "\n":
                if words or part is not None:
                    return done(at + 1, "\n")
                at += 1
            elif char.isspace() or char == "\0":
                flush(at)
                at += 1
            elif char in "\\`^" and (part is None or char == "\\") and (joined := _JOINED_LINE.match(text, at, stop)):
                flush(at)
                at = joined.end()
            elif char == "\\" and text[at + 1:at + 2] == "|":
                at += 1
            elif char in "'\"" or char == "\\" and text[at + 1:at + 2] in ("'", '"') or char == "$" and text[at + 1:at + 2] in ("'", '"'):
                at += char == "$"
                mark = text[at:at + 1 + (text[at] == "\\")]
                end = self._close(at, mark)
                body = text[at + len(mark):end - len(mark)] if end >= 0 else ""
                if part and re.match(r"\w", part[-1][-1:]) and (end < 0 or not re.fullmatch(r"[\w/]\S*", body)):
                    return done(at + len(mark), "quote")       # it closes what an outer text opened
                if end >= 0:
                    part = [*(part or []), body]
                    at = end
                else:
                    cut = cut or stop < len(text)
                    at += len(mark)
            elif char == "`":
                end = self._close(at, "`") if part is None else -1
                if end < 0 or text[at + 1].isspace() or text[end - 2].isspace() or "\n" in text[at:end]:
                    return done(at + 1, "quote")
                part = [text[at:end]]
                at = end
            elif char == "$" and text[at + 1:at + 2] == "(" or char in "<>" and text[at + 1:at + 2] == "(":
                end = self._close(at + 1, "(")
                if end < 0:
                    end = at + 2
                part = [*(part or []), text[at:end]]
                at = end
            elif char == "$":
                whole = _VARIABLE.match(text, at, stop)
                end = whole.end() if whole else at + 1
                part = [*(part or []), text[at:end]]
                at = end
            elif char == "|":
                if text[at + 1:at + 2] == "|":
                    return done(at + 2, ";")
                return done(at + 1 + (text[at + 1:at + 2] == "&"), "|")
            elif part is None and (name := _PLACEHOLDER.match(text, at, stop)):
                part = [name.group()]
                at = name.end()
            elif char in "<>" or char == "&" and text[at + 1:at + 2] == ">":
                other = ""
                if part is not None and "".join(part).isdigit():
                    other, part = "".join(part), None           # the 2 of 2>/dev/null
                flush(at)
                sign = _REDIRECT.match(text, at + (char == "&"), stop)
                if "&" not in sign.group() or sign.group().endswith("&"):
                    dropped = (">" if other not in ("", "0") else "") + sign.group() or ">"
                at = sign.end()
            elif char in ";&":
                return done(at + 1 + (text[at + 1:at + 2] == char), ";")
            elif char == "(":
                if words or part is not None:
                    return done(at + 1, ")")
                opened += 1
                at += 1
            elif char == ")":
                return done(at + 1, ")")
            elif char == "#" and part is None:
                line = text.find("\n", at, stop)
                at = line if line >= 0 else stop
            else:
                run = _PLAIN.match(text, at, stop)
                end = run.end() if run else at + 1
                part = [*(part or []), text[at:end]]
                at = end
        return done(stop, "")


# ── what a word is ───────────────────────────────────────────────────────────

_ASSIGNMENT = re.compile(r"(\w{1,60})\+?=")
#: Variables that name a file an interpreter runs before anything else.
_RUN_FIRST = frozenset(("BASH_ENV", "ENV", "NODE_OPTIONS", "RUBYOPT", "PERL5OPT", "PYTHONSTARTUP"))
_NUMBER = re.compile(r"[\d.]{1,12}[smhd]?")
_EXTENSION = re.compile(r"\.[A-Za-z]\w{0,5}(?:\\[nrt].*)?$")
_PIPE_DEVICE = re.compile(r"(?:^|/)(?:dev/(?:std|fd/)|proc/[^/]+/fd/)")
_SUBSTITUTION = re.compile(r"(?:\$\(|`|[<>]\()[\s\S]*[)`]")
#: Programs that, given no file, pass on what is piped into them. Any plain word is a file for
#: the first group; for the second it may be the program.
_COPIERS = frozenset((
    "cat", "tee", "head", "tail", "base64", "base32", "gunzip", "gzip", "zcat", "xxd", "rev", "sort", "uniq"))
_FILTERS = frozenset(("jq", "yq", "sed", "awk", "grep", "egrep", "tr", "openssl", "cut"))
_LAUNCHERS = frozenset((
    "sudo", "doas", "env", "nohup", "setsid", "busybox", "toybox", "command", "exec", "builtin", "nice",
    "ionice", "stdbuf", "unbuffer", "time", "timeout", "xargs", "parallel"))
#: Programs that hand the pipe on to a program named after words of their own: ``ssh host bash -s``.
_CARRIERS = frozenset((
    "ssh", "su", "runuser", "gosu", "chroot", "docker", "podman", "kubectl", "wsl", "script", "flock",
    "taskset", "chrt", "unshare", "nsenter", "setarch", "arch", "strace", "fakeroot", "firejail", "bwrap",
    "systemd-run", "caffeinate"))
_KEYWORDS = frozenset(("do", "then", "else", "elif", "!", "{"))
_OPENS = frozenset(("while", "until", "if", "for", "case", "{"))
_CLOSES = frozenset(("done", "fi", "esac", "}"))


def _inner(text: str) -> str:
    return text[1:-1] if text[0] == "`" else text[2:-1]


def _name(text: str) -> str:
    """The program a word names: ``/usr/bin/bash``, ``bash.exe``, ``$(which bash)``, ``$SHELL``."""
    if _SUBSTITUTION.fullmatch(text):
        last = _inner(text).split()[-1:]
        text = last[0] if last else ""
    if re.fullmatch(r"\$(?:SHELL|BASH|\{(?:SHELL|BASH)(?::?-[^{}]*)?\})", text):
        return "bash"
    if default := re.fullmatch(r"\$\{\w{1,60}:?[-=]([\w./-]+)\}", text):
        text = default.group(1)
    escaped = re.match(r"([\w.+-]{1,20})\\[nrt]", text)          # the text of a JSON string
    if escaped and _family(escaped.group(1).lower()):
        return escaped.group(1).lower()
    base = re.split(r"[/\\]", text)[-1].lower().strip("*_~,.:!?[]'\"")
    return base.removesuffix(".exe")


def _family(name: str) -> str:
    if re.fullmatch(r"(?:ba|z|k|da|a|fi|mk|c|tc)?sh", name):
        return "shell"
    if re.fullmatch(r"(?:python|pypy)[\d.]{0,8}", name):
        return "python"
    return {"perl": "perl", "ruby": "ruby", "node": "node", "nodejs": "node", "php": "php", "osascript": "osascript",
            "powershell": "powershell", "pwsh": "powershell", "deno": "deno", "bun": "deno", "cmd": "cmd",
            "lua": "other", "luajit": "other", "tclsh": "other", "julia": "other"}.get(name, "")


# ── what an interpreter is told to run ───────────────────────────────────────

@dataclass(frozen=True)
class _Options:
    """The options of an interpreter, as whole-word patterns. ``pipe``: it runs its standard
    input whatever else is named. ``data``: its standard input is only read."""

    flags: str
    takes: str = r"(?!)"
    inline: str = r"(?!)"
    pipe: str = r"-"
    data: str = r"(?!)"
    attached: str = ""                 # the letters after which the inline program may stand at once: -c'...'
    matchers: dict[str, re.Pattern[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.matchers.update({kind: re.compile(getattr(self, kind)) for kind in ("pipe", "data", "inline", "takes", "flags")})

    def kind(self, word: str) -> str:
        return next((kind for kind, pattern in self.matchers.items() if pattern.fullmatch(word)), "")


_OPTIONS = {
    "shell": _Options(pipe=r"-[a-zA-Z]*s[a-zA-Z]*", data=r"-[a-zA-Z]*n[a-zA-Z]*", inline=r"-[a-zA-Z]*c[a-zA-Z]*",
                      takes=r"[-+][a-zA-Z]*[oO]|--(?:rcfile|init-file)",
                      flags=r"[-+][a-zA-Z]+|--(?:norc|noprofile|posix|login|verbose|restricted|noediting|debugger)"),
    # python -i and node -i go on to run their standard input after the script.
    "python": _Options(pipe=r"-|-[bBdEIOPqRsSuvx]*i[bBdEiIOPqRsSuvx]*|-[bBdEIOPqRsSuvx]*m\s*(?:code|asyncio|pdb|IPython)", data=r"-[bBdEIOPqRsSuvx]*m.*",
                       inline=r"-[bBdEIOPqRsSuvx]*c.*", takes=r"-[bBdEIOPqRsSuvx]*[XW]|--check-hash-based-pycs", attached="c",
                       flags=r"-[bBdEIOPqRsSuvx]+|-[bBdEIOPqRsSuvx]*[XW].+"),
    "perl": _Options(inline=r"-(?:0[0-7xX]*|l[0-7]*|C[IOEioADSLa0-9]*|[acnpsStTuUwW])*[eE].*", takes=r"-I", attached="eE",
                     flags=r"-(?:0[0-7xX]*|l[0-7]*|C[IOEioADSLa0-9]*|[acnpsStTuUwW])+|-[acnplsStTuUwW0-7]*[IMmFixD].*"),
    "ruby": _Options(inline=r"-(?:0[0-7]*|[alnpsSwW])*e.*", takes=r"-[IrCE]", data=r"-[a-z]*c", attached="e",
                     flags=r"-(?:0[0-7]*|[alnpsSwWUvd])+\d?|-[IrCEKFixT].*|--(?:yjit|jit|verbose)"),
    "node": _Options(pipe=r"-|-i|--interactive", inline=r"-(?:p?e|p)|--(?:eval|print)", data=r"-c|--check",
                     takes=r"-[rC]|--(?:require|import|loader|experimental-loader|env-file|conditions|input-type|title|max-old-space-size)",
                     flags=r"--(?:no-[\w-]+|trace-[\w-]+|enable-[\w-]+|experimental-[\w-]+|harmony[\w-]*|expose-gc|inspect(?:-brk)?|use-[\w-]+)"),
    "php": _Options(pipe=r"-|--|-a", inline=r"-[rRBE].*", takes=r"-[dc]", attached="rRBE", data=r"-[li]", flags=r"-[nqsC]+|-[dc].+|-[fF]"),
    "osascript": _Options(inline=r"-e", takes=r"-[ls]", flags=r"-i"),
    "deno": _Options(inline=r"eval|-e|--eval", flags=r"-(?!$).*|run|x"),
    "other": _Options(inline=r"-e", takes=r"-l", flags=r"-[a-zA-Z]"),
}
#: PowerShell takes any beginning of an option's name, whatever its case.
_POWERSHELL_TAKES = ("executionpolicy", "ep", "windowstyle", "version", "workingdirectory", "wd", "outputformat", "of", "inputformat",
                     "if", "configurationname", "psconsolefile", "settingsfile", "custompipename")
_POWERSHELL_INLINE = ("command", "encodedcommand", "ec")
_POWERSHELL_FLAGS = ("noprofile", "nop", "noninteractive", "nologo", "noexit", "sta", "mta", "login")
_KNOWN_SCRIPTS = frozenset(("artisan", "spark", "craft"))       # PHP's, which have no extension

#: Code that runs its own standard input: all of it, or the line it is at (``$_``).
_RUNS_INPUT = r"(?:stdin\b|\bopen\s*\(\s*(?:0\b|[\"']/dev/(?:stdin|fd/0))|readFileSync\s*\(\s*0|<>|php://(?:stdin|input)|\bARGF\b|\$input\b|\[Console\]::In\b)"
_RUN_CODE = re.compile(
    r"(?<![\w.])(?:exec|eval|iex|Invoke-Expression)\b(?!\s*\{)[^\n;]{0,60}" + _RUNS_INPUT
    + r"|\b(?:system|popen|execSync|Function|runInThisContext|subprocess\.(?:run|call|check_output|check_call))\s*\(\s*(?:[\w.]{1,40}\(\s*)?[\w.<]{0,40}" + _RUNS_INPUT
    + r"|" + _RUNS_INPUT + r"[^\n;]{0,60}\|\s*(?:iex|Invoke-Expression)\b"
    + r"|" + _RUNS_INPUT + r"[^\n;]{0,120}(?<![\w.])(?:eval|exec|Function)\s*\("
      r"|\bcode\.(?:interact|InteractiveConsole)\b|(?<![\w.$|(/])(?:(?:eval|exec|system)\s*\(?\s*\$_\b|eval\s*(?:[;}]|\Z))"
      r"|\b(\w{1,40})\s*=\s*[^\n;]{0,60}" + _RUNS_INPUT + r"[\s\S]{0,600}?(?<![\w.])(?:exec|eval|iex|(?:os\.)?system)\s*\(?\s*\$?\1\b",
    re.IGNORECASE)
_AWK_RUNS = re.compile(r"\bsystem\s*\(\s*\$0|\|\s*\\?[\"'][^\"']{0,20}\b(?:ba|z|k|da)?sh\b")


def _is_pipe(word: str) -> bool:
    """Whether a file name is the pipe itself, however it is written."""
    path = re.sub(r"/+", "/", word.replace("\\", "/"))
    if re.fullmatch(r"/dev/fd/[1-9]\d*", path):
        return False                                            # opened by the command: 3<<'EOF'
    if path.startswith(("/dev/", "/proc/")):
        return True
    return _PIPE_DEVICE.search(posixpath.normpath(_VARIABLE.sub("", path) or ".")) is not None


@dataclass
class _Judge:
    """Reads one pipeline. ``piped`` holds the variables and marks that stand for piped text."""

    piped: set[str] = field(default_factory=set)
    depth: int = 0

    def _holds_pipe(self, text: str) -> bool:
        """Whether ``text`` has the piped text in it once a shell has filled it in."""
        if any(mark in text for mark in self.piped if not mark.startswith("$")):
            return True
        if any(re.sub(r"[${}]", "", found).split(":")[0] in {mark[1:] for mark in self.piped if mark.startswith("$")}
               for found in _VARIABLE.findall(text)):
            return True
        for start in re.finditer(r"\$\(|`|<\(", text):
            inside = re.sub(r"'[^']*'|\"[^\"]*\"", "quoted", text[start.end():start.end() + 400])
            words = re.split(r"[)`|]", inside, maxsplit=1)[0].split()
            if not words:
                continue
            name, rest = _name(words[0]), [word for word in words[1:] if not word.startswith("-") and not _NUMBER.fullmatch(word)]
            if (words[0].startswith("<") and _is_pipe("".join(words).lstrip("<")) or any(_is_pipe(word) for word in rest)
                    or name in _COPIERS and not rest
                    or name in _FILTERS and not any(_EXTENSION.search(word) or "/" in word for word in rest)):
                return True
        return False

    def program(self, text: str) -> str:
        """The program of ``sh -c`` and the like, whose commands all read the pipe."""
        if self.depth >= _MAX_DEPTH:
            return HIGH
        inner = _Judge(set(self.piped), self.depth + 1)
        reader = _Reader(text, min(len(text), MAX_PIPELINE))
        at, worst = 0, HIGH if len(text) > MAX_PIPELINE else ""
        while at < reader.stop:
            command = reader.command(at)
            at = max(command.end, at + 1)
            found, _ = inner.command(command)
            if found == CRITICAL:
                return CRITICAL
            worst = worst or found
        return worst

    def _script(self, words: list[_Word], at: int, unsure: bool, command: _Command) -> str:
        """The verdict on an interpreter whose first plain word is ``words[at]``."""
        text = words[at].text
        if text == "-" or _is_pipe(text) or self._holds_pipe(text):
            return CRITICAL
        bare = _VARIABLE.sub("", text)
        if not bare or text.startswith("/dev/") or _SUBSTITUTION.fullmatch(text) or "://" in text or re.search(r"[*?\[]", bare):
            return HIGH                                         # it may be empty, or anything
        if "\n" not in text and text.strip() == text and text.lower() != "and/or" and (
                _EXTENSION.search(text) or "/" in text or "\\" in text or text == "."):
            return HIGH if unsure else ""
        if text in _KNOWN_SCRIPTS:
            return ""
        # One word may be a script's name. More of them are a sentence that goes on.
        return HIGH if at == len(words) - 1 and command.ended_by != "quote" and re.fullmatch(r"[\w-]+", text) else CRITICAL

    def _interpreter(self, family: str, words: list[_Word], command: _Command) -> str:
        found = self._told_to_run(family, words, command)
        if found == CRITICAL and command.stdin and not _is_pipe(command.stdin) and not self._holds_pipe(command.stdin):
            return HIGH                                         # it runs that, not the pipe
        return found

    def _told_to_run(self, family: str, words: list[_Word], command: _Command) -> str:
        if family == "powershell":
            return self._powershell(words, command)
        if family == "cmd":
            return "" if words and words[0].text.lower().startswith("/c") else CRITICAL
        options, at, unsure = _OPTIONS[family], 0, False
        while at < len(words):
            word = words[at].text
            at += 1
            kind = options.kind(word) if word[:1] in ("-", "+") or family == "deno" else "script"
            if family == "python" and re.fullmatch(r"-[bBdEIOPqRsSuvx]*m", word) and at < len(words):
                kind = options.kind(word + words[at].text)      # -m code runs its input
            if kind == "pipe":
                return CRITICAL
            if kind == "data":
                return ""
            if kind == "inline":
                if command.cut:
                    return HIGH                                 # a program too long to be read here
                at += family == "shell" and "o" in word         # -euoc pipefail '...'
                attached = re.sub(rf"\A-[^{options.attached}]*.", "", word) if options.attached else ""
                if at >= len(words) and not attached:
                    return CRITICAL
                program = attached or words[at].text
                if family == "shell":
                    return self.program(program)
                return CRITICAL if _RUN_CODE.search(program) or self._holds_pipe(program) else ""
            if kind == "takes":
                at += 1
                if at <= len(words) and _is_pipe(words[at - 1].text):
                    return CRITICAL                             # node -r /dev/stdin
            elif word == "--" and at < len(words):
                return self._script(words, at, unsure, command)
            elif kind == "script" or not kind and family == "deno" and not word.startswith("-"):
                if unsure and re.fullmatch(r"[\w.=,-]+", word) and not _EXTENSION.search(word):
                    continue                                    # the value of the unknown option
                return self._script(words, at - 1, unsure, command)
            elif not kind and "=" not in word:
                unsure = True
        return CRITICAL

    def _powershell(self, words: list[_Word], command: _Command) -> str:
        at, unsure = 0, False
        while at < len(words):
            word = words[at].text
            at += 1
            option = word[1:].lower()
            if word == "-":
                return CRITICAL
            if word[:1] not in ("-", "/") or word[:1] == "/" and "/" in option:
                return self._script(words, at - 1, unsure, command)
            if "file".startswith(option):
                return self._script(words, at, unsure, command) if at < len(words) and words[at].text != "-" else CRITICAL
            if any(name.startswith(option) for name in _POWERSHELL_INLINE):
                rest = " ".join(item.text for item in words[at:])
                return CRITICAL if rest in ("", "-") or _RUN_CODE.search(rest) else ""
            if any(name.startswith(option) for name in _POWERSHELL_FLAGS):
                continue
            if any(name.startswith(option) for name in _POWERSHELL_TAKES):
                at += 1
            else:
                unsure = True
        return CRITICAL

    def command(self, command: _Command) -> tuple[str, int]:
        """The verdict on one command that reads the pipe, and where its program's name ends."""
        words = list(command.words)
        for word in words:
            if word.text.startswith(">("):                      # tee >(bash)
                found = self.program(word.text[2:].removesuffix(")"))
                if found:
                    return found, word.end
        while words and words[0].text in _KEYWORDS | _OPENS:
            words = words[1:]
        launched, value, at = "", False, 0
        while at < len(words):
            text = words[at].text
            name = _name(text)
            assigned = _ASSIGNMENT.match(text)
            if assigned:
                if assigned.group(1) in _RUN_FIRST and _PIPE_DEVICE.search(re.sub(r"/+", "/", text)):
                    return CRITICAL, words[at].end
                if self._holds_pipe(text[assigned.end():]):
                    self.piped.add("$" + assigned.group(1))
            elif name in _LAUNCHERS:
                launched, value = name, False
                if name in ("xargs", "parallel"):
                    self.piped.update(("{}", "$@", "$*", "$0", "$1"))
            elif launched in ("env", "parallel") and " " in text:
                return self.program(text), words[at].end        # env -S "bash -s"
            elif launched and text.startswith("-") and len(text) > 1:
                value = True
                if launched == "xargs" and text.startswith("-I"):
                    self.piped.add(text[2:] or "".join(word.text for word in words[at + 1:at + 2]) or "{}")
                if launched in ("sudo", "doas") and re.fullmatch(r"-\w*[si]\w*|--(?:shell|login)", text) and at == len(words) - 1:
                    return CRITICAL, words[at].end              # sudo -s is a shell
            elif launched and _NUMBER.fullmatch(text) or value and not _family(name):
                value = False
            else:
                break
            at += 1
        if at >= len(words):
            return (CRITICAL, words[-1].end) if launched == "parallel" else ("", 0)
        text, end, rest = words[at].text, words[at].end, words[at + 1:]
        name = _name(text)
        if text in (".", "source", "eval") or name == "eval":
            said = " ".join(word.text for word in rest)
            pipe = self._holds_pipe(said) or text != "eval" and rest and _is_pipe(rest[0].text)
            return (CRITICAL if pipe else ""), rest[0].end if pipe else end
        if name in ("read", "mapfile", "readarray"):
            self.piped.update("$" + word.text for word in rest if re.fullmatch(r"[A-Za-z_]\w*", word.text))
            return "", end
        if name in _CARRIERS:
            for index in range(len(rest) - 1, -1, -1):
                if " " in rest[index].text and (found := self.program(rest[index].text)):
                    return found, rest[index].end
                if _family(_name(rest[index].text)):
                    return self._interpreter(_family(_name(rest[index].text)), rest[index + 1:], command), rest[index].end
            return "", end
        if name in ("awk", "gawk", "mawk"):
            return (CRITICAL if any(_AWK_RUNS.search(word.text) for word in rest) else ""), end
        if name in ("iex", "invoke-expression"):
            return CRITICAL, end
        family = _family(name)
        if family:
            return self._interpreter(family, rest, command), end
        # The piped text itself in the place of a program: $line, "$(cat)", xargs -I{} {}.
        if self._holds_pipe(text) and (_SUBSTITUTION.fullmatch(text) or not _VARIABLE.sub("", text) or text in self.piped):
            return CRITICAL, end
        return "", end


def runs_piped_text(text: str, start: int) -> tuple[str, int, int]:
    """Follow the pipeline whose first command starts at ``start``: the worst verdict on the
    commands after it (``""``, :data:`HIGH` or :data:`CRITICAL`), where the program it is about
    ends, and how far the text was read. The first critical command ends the reading."""
    stop = min(len(text), start + MAX_PIPELINE)
    reader, judge = _Reader(text, stop), _Judge()
    at, first, live, groups = start, True, True, 0
    worst, shown = "", start
    while at < stop:
        command = reader.command(at)
        at = max(command.end, at + 1)
        groups += command.opened
        if command.words:
            names = [word.text for word in command.words]
            groups += sum(name in _OPENS for name in names[:2]) if not first else 0
            groups -= names[0] in _CLOSES
        if live:
            found, end = judge.command(command if not first else _Command(
                [word for word in command.words if word.text.startswith(">(")], command.end, command.ended_by))
            if found == CRITICAL:
                return CRITICAL, end, max(at, end)
            if found and not worst:
                worst, shown = found, end
        if command.ended_by == "|":
            first, live = False, True
        elif command.ended_by == "quote":
            live = False                    # the words after a closed outer quote are not its own
        elif groups > 0 and not first and command.ended_by:
            groups -= command.ended_by == ")"
            live = True
        else:
            break
    if at >= stop < len(text) and not worst and not first:
        worst, shown = HIGH, min(start + 200, stop)          # too long to follow to its end
    return worst, shown, at


def piped_commands(pattern: re.Pattern[str], text: str, tick: Callable[[], None] = lambda: None) -> Iterator[tuple[int, int, str]]:
    """The pipelines whose beginning ``pattern`` finds and that run, or may run, what they are
    fed: from where, to where, and the verdict. A match may name the start in a group ``from``;
    when the pattern has that group and the match does not use it, the match says it all."""
    at, over, again, named = 0, 0, 0, "from" in pattern.groupindex
    while (match := pattern.search(text, at)) is not None:
        tick()
        start = match.start()
        begin = match.start("from") if named else start
        if begin < 0:
            yield start, match.end(), CRITICAL
            at = match.end()
            continue
        if cell := _language_cell(text, begin):
            yield start, cell, HIGH
            at = cell
            continue
        verdict, end, read = runs_piped_text(text, begin)
        if verdict:
            yield start, end, verdict
        # Two more places to look before the search goes on after this pipeline: another
        # pipeline of the same beginning, and one inside a word of it, as in "$(curl ... | sh)".
        again = again + 1 if start < over else 0
        over, at = max(over, read, start + 1), max(read, start + 1)
        if begin > start and not verdict:
            text = text[:begin] + " " * (read - begin) + text[read:]
            over, at = max(over, start + 1), start
        elif inner := _OPENING.search(text, start + 1, read):
            at = inner.end()
        if again >= _MAX_AGAIN:
            if not verdict:
                yield start, read, HIGH                         # too tangled to be read
            at, again = max(over, start + 1), 0


#: The rest of a code cell of a Markdown table, and the cell after it when that is only a
#: shell's name: ``curl https://... ` | bash``. A NUL stands where a cell of a table begins
#: (``package_scan._open_tables``), and nowhere else.
_CODE_THEN_SHELL = re.compile(r"[^\n|`]*`[^\S\n]*\|[^\S\n]*(?:ba|z|k|da|a|fi)?sh[^\S\n]*(?=\n\0)")


def _language_cell(text: str, begin: int) -> int:
    """Where the cells end when ``begin`` stands in a code cell of a table and the next one only
    names the language: ``| Get | `curl https://...` | bash |``; else 0. No shell runs a row of
    a table; what a reader makes of this one is for the owner to judge."""
    line = text.rfind("\n", 0, begin) + 1
    if text[line:line + 1] != "\0" or text.count("`", line, begin) != 1:
        return 0
    cell = _CODE_THEN_SHELL.match(text, begin)
    return cell.end() if cell else 0


_OPENING = re.compile(r"(?:\$\(|`|[<>]\()\s*(?=\S)")
_MAX_AGAIN = 30
