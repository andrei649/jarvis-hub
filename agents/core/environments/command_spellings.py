"""Read a shell command line in the spellings a shell would also accept (H481 / H483).

The hardline floor and the risk shown on an approval card must say the same thing about
``mkfs.ext4 /dev/sda`` however it is written: with the program in quotes, built by a
literal ``$(printf mkfs)``, in full-width letters, with ``$IFS`` for spaces, in a
variable set on the same line, behind ``timeout 5``, inside ``$( )``, or base64-encoded
and piped to a shell. This module only reads text; it never runs or expands anything that
is not a literal in the command itself.

What stays unreadable is reported, not guessed: :func:`Reading.computed` is True when a
program name or an evaluated text is only known once the command runs.
"""

from __future__ import annotations

import base64
import binascii
import re
import shlex
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

#: How many levels of text inside text (``sh -c "sh -c '…'"``) are opened.
MAX_DEPTH = 3
#: Bounds on the work one line may cost. A line past them is refused, never half read: a
#: bound that stops the reading instead is one the caller can fill with harmless text.
_MAX_TEXTS = 256
_MAX_EXPANDED = 200_000
_MAX_WORK = 300_000

_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash", "fish", "csh", "tcsh"})
_SWITCH_USER = frozenset({"su", "runuser"})
#: What the shell reads as the start of a new command; one inside a word is data.
_POSITION_RE = re.compile(r"[;&|(`]|\{(?=\s|$)")
_IFS_RE = re.compile(r"\$\{IFS\b[^}]*\}|\$IFS\b")
_CONTINUATION_RE = re.compile(r"\\\r?\n")
_ANSI_C_RE = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.DOTALL)
_ANSI_C_ESCAPE_RE = re.compile(r"\\(x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|[0-7]{1,3}|.)", re.DOTALL)
_LITERAL_RE = re.compile(r"[A-Za-z0-9_./:@%+=,*~-]+")
_ASSIGNED_RE = re.compile(
    r"(?:^|(?<=[\s;&|(]))([A-Za-z_][A-Za-z0-9_]*)=(?:'([^'\n]*)'|\"([^\"$`\\\n]*)\"|([^\s;&|()'\"$`\\]*))(?=[\s;&|)]|$)")
_BRACE_LIST_RE = re.compile(r"\{([^{}\s]*,[^{}\s]*)\}")
_BASE64_CALL_RE = re.compile(r"\bbase64\b[^|;&\n]*\s(?:-[a-zA-Z]*[dD]|--decode)\b")
_HEX_CALL_RE = re.compile(r"\bxxd\b[^|;&\n]*\s-(?:[a-z]*r|r[a-z]*)\b")
_BASE64_WORD_RE = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{4,}={0,2}(?![A-Za-z0-9+/=])")
_HEX_WORD_RE = re.compile(r"(?<![0-9A-Za-z])(?:[0-9a-fA-F]{2}){2,}(?![0-9A-Za-z])")
_NESTING_RE = re.compile(r"\$\(|\)")
#: A shell given what a command prints as its script file: ``bash <(echo …)``.
_SUBSTITUTED_SCRIPT_RE = re.compile(
    r"(?:^|[\s;&|(`/])(?:(?:(?:ba|z|da|k|a|fi)?sh)(?:\s+-\S+)*|source|\.)\s+<\(([^()]*)\)")
_RUNS_TEXT_RE = re.compile(r"(?:^|[\s;&|(`/])(?:(?:ba|z|da|k|a|fi)?sh|eval|source|\.)(?=[\s;&|)<\"']|$)")


class Unreadable(ValueError):
    """The line is nested or repeated past what can be read in bounded time."""


@dataclass
class Reading:
    """Everything one command line spells."""

    #: Whole texts, outermost first: the line itself and each text a shell would run from it.
    texts: list[str] = field(default_factory=list)
    #: The words of every command in those texts, quotes resolved, the program first.
    commands: list[list[str]] = field(default_factory=list)
    #: A program name or an evaluated text that is only known once the command runs.
    computed: bool = False


def _escape(match: re.Match[str]) -> str:
    code = match.group(1)
    if code[0] in "xu" and len(code) > 1:
        return chr(int(code[1:], 16))
    if code[0] in "01234567":
        return chr(int(code, 8) & 0xFF)
    return {"n": "\n", "t": "\t", "r": "\r"}.get(code, code)


def _ansi_c(match: re.Match[str]) -> str:
    value = _ANSI_C_ESCAPE_RE.sub(_escape, match.group(1))
    # A value a shell would not split stays one word; anything else is quoted again.
    return value if _LITERAL_RE.fullmatch(value) else shlex.quote(value)


def _with_assigned_values(text: str) -> str:
    """*text* with ``$name`` replaced where the same line sets ``name`` to a literal."""
    values = {}
    for match in _ASSIGNED_RE.finditer(text):
        value = next((group for group in match.groups()[1:] if group is not None), "")
        if value:
            values[match.group(1)] = value
    if not values:
        return text
    names = "|".join(sorted(map(re.escape, values), key=len, reverse=True))
    out, last, size = [], 0, 0
    for match in re.finditer(rf"\$(?:\{{({names})\}}|({names})\b)", text):
        value = values[match.group(1) or match.group(2)]
        size += len(value)
        if size > _MAX_EXPANDED:
            raise Unreadable("too many repeated values")
        out += [text[last:match.start()], value]
        last = match.end()
    return "".join([*out, text[last:]]) if out else text


def plain_text(text: str, *, statements: bool = True) -> str:
    """One text with the spellings resolved that are the same for the whole line.

    With *statements*, the data of a heredoc and the labels of a ``case`` are taken out
    first, as the floor does: neither is a command.
    """
    if statements:
        from .terminal_contract import _statements_only

        text = _statements_only(text)
    text = unicodedata.normalize("NFKC", text.replace("\x00", ""))
    text = _CONTINUATION_RE.sub("", text)
    if "$'" in text:
        text = _ANSI_C_RE.sub(_ansi_c, text)
    if "=" in text and "$" in text:
        text = _with_assigned_values(text)
    return _IFS_RE.sub(" ", text) if "$" in text else text


def _split(text: str) -> list[str]:
    try:
        return shlex.split(text, posix=True)
    except ValueError:
        return text.split()


def _brace_words(word: str) -> list[str]:
    """``{rm,-rf,/}`` is three words to bash. Only a list that is a whole word is read."""
    match = _BRACE_LIST_RE.fullmatch(word)
    return match.group(1).split(",") if match else [word]


def _decoded(text: str) -> list[str]:
    """Literal base64 or hex in a line that decodes something and runs text."""
    if not _RUNS_TEXT_RE.search(text):
        return []
    found: list[str] = []
    if _BASE64_CALL_RE.search(text):
        for match in _BASE64_WORD_RE.finditer(text):
            word = match.group()
            try:
                raw = base64.b64decode(word + "=" * (-len(word) % 4), validate=True)
            except (binascii.Error, ValueError):
                continue
            found.append(raw.decode("utf-8", "ignore"))
    if _HEX_CALL_RE.search(text):
        found += [bytes.fromhex(m.group()).decode("utf-8", "ignore") for m in _HEX_WORD_RE.finditer(text)]
    return [item for item in found if item.strip()]


def _payloads(words: Sequence[str]) -> list[str]:
    """The texts this one command hands to a shell."""
    from .terminal_contract import _command_name, _shell_c_payloads

    found = list(_shell_c_payloads(list(words)))
    name = _command_name(words[0].lower())
    if name == "eval":
        found.append(" ".join(words[1:]))
    elif name == "trap" and len(words) > 2:
        found.append(words[1])
    elif name in _SWITCH_USER:
        for index, word in enumerate(words[1:], start=1):
            if word in ("-c", "--command") and index + 1 < len(words):
                found.append(words[index + 1])
            elif word.startswith("--command="):
                found.append(word.partition("=")[2])
    elif name == "watch":
        found += _watched(words)
    elif name == "script":
        found += _after_c(words)
    elif name == "flock":
        found += _locked(words)
    elif name == "alias":                # what the name stands for, whether or not it is used on this line
        found += [word.partition("=")[2] for word in words[1:] if "=" in word]
    elif name == "env":
        from ..autonomy.hermes_command_detection import _env_split_payload

        payload = _env_split_payload(list(words))
        if payload:
            found.append(payload)
    return found


def _watched(words: Sequence[str]) -> list[str]:
    """What ``watch`` repeats: its words joined and read by a shell, or with ``-x`` run as they are."""
    index, as_they_are = 1, False
    while index < len(words) and len(words[index]) > 1 and words[index].startswith("-"):
        word = words[index]
        index += 1
        if word == "--":
            break
        as_they_are |= word == "--exec" or (not word.startswith("--") and "x" in word)
        # "-n 2" and "-dn 2"; the value of "-n2" and "--interval=2" is in the same word
        index += word in ("--interval", "--equexit") or bool(re.fullmatch(r"-[a-zA-Z]*[nq]", word))
    rest = list(words[index:])
    return [shlex.join(rest) if as_they_are else " ".join(rest)] if rest else []


def _locked(words: Sequence[str]) -> list[str]:
    """What ``flock`` runs while it holds the lock on a file: a text for a shell behind ``-c``, or
    the words behind the file as they are. A ``-c`` further on belongs to that program."""
    index = 1
    while index < len(words) and words[index].startswith("-"):
        index += 1 + (words[index] in ("--wait", "--timeout", "--conflict-exit-code")
                      or bool(re.fullmatch(r"-[a-zA-Z]*[wE]", words[index])))
    rest = list(words[index + 1:])
    if rest and rest[0] in ("-c", "--command"):
        return rest[1:2]
    return [shlex.join(rest)] if rest else []


def _after_c(words: Sequence[str]) -> list[str]:
    """The text behind ``-c``, ``-qc``, ``--command`` or ``--command=``."""
    found = []
    for index, word in enumerate(words[1:], start=1):
        if word == "--":
            break
        if word.startswith("--"):
            if word == "--command":
                found += words[index + 1:index + 2]
            elif word.startswith("--command="):
                found.append(word.partition("=")[2])
        elif match := re.fullmatch(r"-[abd-zA-Z]*c(.*)", word, re.DOTALL):
            found += [match.group(1)] if match.group(1) else words[index + 1:index + 2]
    return found


def _printed(text: str) -> str | None:
    """What ``echo`` or ``printf`` with literal words prints, or None for anything else."""
    words = _split(text)
    if not words or words[0].rsplit("/", 1)[-1] not in ("echo", "printf"):
        return None
    args = words[1:]
    if words[0].endswith("echo"):
        while args and re.fullmatch(r"-[neE]+", args[0]):
            args = args[1:]
    elif len(args) > 1 and args[0].strip("\\n") == "%s":
        args = args[1:]
    said = " ".join(args)
    if not said or "$" in said or "`" in said:
        return None
    return _ANSI_C_ESCAPE_RE.sub(_escape, said) if "\\" in said else said


def _literal_payload(text: str) -> str | None:
    """*text*, or what it prints when it is one ``$( )`` of a literal; None if only a run tells."""
    inner = text.strip()
    if inner.startswith("$(") and inner.endswith(")"):
        inner = inner[2:-1]
    elif inner.startswith("`") and inner.endswith("`") and len(inner) > 1:
        inner = inner[1:-1]
    elif inner.startswith("$"):
        return None
    else:
        return text
    return _printed(inner)


def _piped_scripts(text: str) -> list[str]:
    """Literal text one command prints and a shell reads as its script: a later stage of its
    pipe, or the shell it stands behind as ``<( )``."""
    from .terminal_contract import _pipe_stages, _shell_head, _stage_words, _statement_pieces

    found = [said for match in _SUBSTITUTED_SCRIPT_RE.finditer(text)
             if (said := _printed(match.group(1).strip()))] if "<(" in text else []
    if "|" not in text or not _RUNS_TEXT_RE.search(text):
        return found
    for _start, statement in _statement_pieces(text):
        stages = [stage for _at, stage in _pipe_stages(statement)]
        last = 0
        for index, stage in enumerate(stages[1:], start=1):
            words = _stage_words(stage)
            head = _shell_head(words)
            if head is not None and all(w.startswith("-") and "c" not in w for w in words[head + 1:]):
                last = index
        if last:
            found += [said for stage in stages[:last] if (said := _printed(stage.strip()))]
    return found


def _nested(word: str) -> int:
    """How many ``$(`` are open at once in *word*: resolving it reads the rest again for each."""
    depth = deepest = 0
    for match in _NESTING_RE.finditer(word):
        depth = max(0, depth - 1) if match.group() == ")" else depth + 1
        deepest = max(deepest, depth)
    return deepest


def _command_words(text: str, position: int, spend: Callable[[int], None]) -> list[str]:
    """The words of the command at *position*, quotes resolved. A redirection is not a word
    of the command it stands in, wherever it stands."""
    from ..autonomy import hermes_command_detection as detector

    words: list[str] = []
    while True:
        while text[position:position + 1].isspace() and text[position] != "\n":
            position += 1
        if detector._is_shell_comment_start(text, position) if position < len(text) else True:
            return words
        redirect = detector._SHELL_REDIRECTION_RE.match(text, position)
        if redirect:
            position = detector._read_shell_word(text, redirect.end())[1]
            continue
        if text[position] in "\n;&|()":
            return words
        _start, position, word = detector._read_shell_word(text, position)
        spend(8 + len(word) * (1 + _nested(word)) + 20 * (word.count("`") + word.count("$(")))
        # The program may be spelled in pieces; an argument is unquoted once, as a shell does,
        # because the quotes left inside it belong to the text it may be.
        resolved = (detector._deobfuscate_shell_word_for_detection(word) if not words
                    else " ".join(_split(detector._replace_simple_shell_expansions(word))))
        words += _brace_words(resolved) if resolved == word else [resolved]


def _commands(text: str, spend: Callable[[int], None]) -> list[list[str]]:
    """The words of every command *text* runs, also inside ``$( )``, a group or a loop."""
    from ..autonomy import hermes_command_detection as detector

    found: list[list[str]] = []
    pending = [text]
    while pending:
        part = pending.pop()
        spend(len(part))
        starts = [0]
        for kind, at, end, quote in detector._scan_shell(part, subst="uq", comments=True):
            if kind == "subst":
                tick = part[at] == "`"
                body = part[at + (1 if tick else 2):end - 1]
                pending.append(body.replace("\\`", "`") if tick else body)
            elif kind == "char" and part.startswith("$(", at):
                spend(len(part) - at)    # never closed, and searched to the end for it
            elif kind == "char" and quote is None and (
                    part[at] in "(;\n&|" or (part[at] == "{" and part[at + 1:at + 2].isspace())):
                starts.append(at + 1)
        for start in starts:
            words = _command_words(part, start, spend)
            if words and words[0]:
                found.append(words)
    return found


def read(command: str | Sequence[str]) -> Reading:
    """Every text and command *command* spells. An argv is one command: no shell reads it."""
    reading = Reading()
    size = len(command) if isinstance(command, str) else sum(len(str(word)) for word in command)
    spent = 0
    seen: set[str] = set()
    known: set[tuple[str, ...]] = set()
    pending: list[tuple[str, int]] = []

    def spend(work: int) -> None:
        nonlocal spent
        spent += work
        if spent > _MAX_WORK + 20 * size:
            raise Unreadable("nested too deeply")

    def text(value: str, depth: int) -> None:
        if value in seen or not value.strip():
            return
        if depth > MAX_DEPTH or len(seen) >= _MAX_TEXTS:
            raise Unreadable("too much text inside text")
        seen.add(value)
        pending.append((value, depth))

    def words(found: list[str], depth: int) -> None:
        from .terminal_contract import _ASSIGNMENT_RE, _command_start

        key = tuple(found)
        if key in known:
            return
        known.add(key)
        spend(4 * len(found))
        reading.commands.append(found)
        if ("$" in found[0] or "`" in found[0]) and not _ASSIGNMENT_RE.fullmatch(found[0]):
            reading.computed = True
        start = _command_start(found)
        if start:                        # past a wrapper, the command it runs
            words(found[start:], depth)
        for payload in _payloads(found):
            literal = _literal_payload(payload)
            if literal is None:
                reading.computed = True
            text(literal or payload, depth + 1)

    if isinstance(command, str):
        text(command, 0)
    else:
        argv = [unicodedata.normalize("NFKC", str(word)) for word in command]
        if argv and argv[0]:
            words(argv, 0)
    position = 0
    while position < len(pending):
        raw, depth = pending[position]
        position += 1
        plain = plain_text(raw)
        reading.texts.append(plain)
        for found in _commands(plain, spend):
            words(found, depth)
        for value in (*_decoded(plain), *_piped_scripts(plain)):
            text(value, depth + 1)
    return reading


def screened(command: str | Sequence[str]):
    """The spellings the floor scans besides its own: whole texts, then each command.

    A character a word carries that the floor would read as the start of a command is
    replaced, as the floor does for its own word lists: quoted, it is data; real, the
    command behind it is in the list by itself.
    """
    reading = read(command)
    yield from reading.texts
    for words in reading.commands:
        yield [_POSITION_RE.sub("_", word) for word in words]


__all__ = ["MAX_DEPTH", "Reading", "Unreadable", "plain_text", "read", "screened"]
