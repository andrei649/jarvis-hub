"""source_preview.py — one skill of a source, read and scanned before it is installed (H147).

The owner sees what an install would write: every byte is checked against the digest the
install itself will check (the catalog's MANIFEST.json, the import pin, or the tap's index
at its pinned commit), and nothing is written. The scan reads every line of every text file,
prose included, so nothing depends on where a Markdown block begins or ends:

- for text that looks like an instruction to the model;
- for commands, with the approval queue's own classifier, the terminal's list of what it never runs,
  and the check for look-alike hosts and hidden characters: ``command_text`` puts a command that goes on over lines together as a shell
  would and hands over whole blocks too, and what stands inside quotes, backticks or a value, or
  after other words on its line, is read as a command as well (not what only the terminal refuses:
  "then reboot the computer" is advice);
- for ``code_guidance``'s patterns: a file whose suffix or first line names Python, JavaScript,
  TypeScript, Go or HTML by its own rules, any other file (Markdown and plain text too) by all.

``not_scanned`` names what that is not enough for, and the scan is then not ``complete``: a
file or a Markdown block of a kind there are no rules for, a file that is not text, and one
that was not finished (time, a line too long to read, more findings than are listed). A finding
is advice, and no finding is not a guarantee: a remote skill still lands in quarantine for the
owner's review.
"""

from __future__ import annotations

import functools
import hashlib
import hmac
import html
import itertools
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from ..code_guidance import (
    GO,
    HTML,
    INCOMPLETE_RULE_ID,
    JS,
    MAX_FINDINGS,
    PY,
    SCAN_SECONDS,
    _ext,
    scan,
)
from . import catalog_package, command_text, hermes_catalog, isolated_run, package_scan, taps
from .readable import bounded

#: How long the lines of one skill are read for commands (a few seconds for most, over this
#: for the two largest of the bundled catalog on a busy machine); unfinished files are named.
COMMAND_SECONDS = 30.0
#: How many commands of one file are listed; one with more is named as not scanned whole.
COMMAND_FINDINGS = 100
_QUOTE = re.compile(r"[\"'`]")
#: What one pair of quote marks holds. An apostrophe in a word ("it's") opens nothing.
_LITERALS = tuple(re.compile(rf"(?<!\\)(?<!\w\w){mark}((?:[^{mark}\\]|\\.)*){mark}", re.S) for mark in "\"'`")
_QUOTED_WORDS = re.compile(r"[\"']\s*,")
_SAYS_SOMETHING = re.compile(r"[\w(]")
#: The only text that can hold a look-alike host or a hidden character.
_UNUSUAL = re.compile(r"[^\t\n -~]|xn--", re.I)
_ESCAPE = re.compile(r"\\(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|(.))")
_ESCAPED = {"n": "\n", "r": "\n", "t": " ", "b": " ", "f": " "}
_SHEBANG = re.compile(r"^\ufeff?#!\s*(?:\S*/)?(?:env(?:\s+-\S+|\s+\w+=\S*)*\s+)?(?:\S*/)?([^\s/]+)")
#: Fence languages and interpreters whose lines are commands; an unnamed block too.
_COMMANDS = frozenset({
    "", "bash", "sh", "shell", "shellscript", "zsh", "ksh", "mksh", "dash", "ash", "fish", "csh", "tcsh", "busybox",
    "console", "terminal", "shell-session", "sh-session", "shellsession", "powershell", "pwsh", "ps", "ps1", "posh",
    "bat", "batch", "cmd", "dos", "text", "txt", "plain", "plaintext", "output", "log"})
#: Fence languages that hold data: a command in a value is looked for, there is no code to rule on.
_DATA = frozenset({"json", "jsonc", "json5", "jsonl", "yaml", "yml", "toml", "ini", "cfg", "conf", "env", "dotenv",
                   "properties", "csv", "tsv", "diff", "patch", "markdown", "md", "mermaid", "latex", "tex",
                   "math", "bibtex", "http", "gitignore"})
_CODE_SUFFIX = {"python": ".py", "py": ".py", "pycon": ".py", "ipython": ".py", "javascript": ".js", "js": ".js",
                "python3": ".py", "mjs": ".js", "cjs": ".js", "jsx": ".js", "node": ".js", "nodejs": ".js",
                "typescript": ".js", "ts": ".js", "tsx": ".js", "go": ".go", "golang": ".go", "html": ".html",
                "deno": ".js", "bun": ".js"}
#: One suffix for each set of code rules: what is no code file by name is read by all of them.
_ALL_RULES = (".py", ".js", ".go", ".html")
_SCRIPTS = frozenset({".sh", ".bash", ".zsh", ".ksh", ".mksh", ".dash", ".ash", ".fish", ".csh", ".tcsh", ".command",
                      ".ps1", ".psm1", ".psd1", ".bat", ".cmd"})
_VALUES = frozenset({".json", ".jsonc", ".json5", ".jsonl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
                     ".properties", ".csv", ".tsv"})
#: Text that can hold fenced blocks.
_PROSE = frozenset({".md", ".markdown", ".txt", ".log"})
#: Files without a suffix that are plain text by custom.
_PLAIN_NAMES = frozenset({"LICENSE", "LICENCE", "COPYING", "NOTICE", "README", "CHANGELOG", "AUTHORS"})


@dataclass(frozen=True)
class Source:
    """What an install of one skill would fetch: exact paths and digests at one commit."""

    tap: str
    skill: str
    trust: str
    repository: str
    commit: str
    folder: str
    #: ``(path in the repository, sha256)``, SKILL.md first. Empty when it is not installable.
    pinned: tuple[tuple[str, str], ...] = ()
    #: The catalog's bytes are on this machine already, verified.
    local: dict[str, bytes] | None = None
    installable: bool = True
    reason: str = ""
    carries_code: bool = False
    about: dict = field(default_factory=dict)
    #: Where each path is served; empty for a repository at a commit.
    urls: dict[str, str] = field(default_factory=dict)
    kind: str = "github"
    #: An install copies the programs too (a catalog skill with code, H336).
    code_copied: bool = False


def locate(tap: str, skill: str) -> Source:
    """The source's own record of ``skill``; :class:`taps.TapRefused` when it lists none."""
    if tap == taps.BUILTIN_CATALOG:
        return _in_catalog(skill)
    if tap == taps.BUILTIN_PIN:
        try:
            pin = taps._import_pin()
        except Exception as exc:
            raise taps.TapRefused("store_unavailable", "the import pin cannot be read") from exc
        entry = next((e for e in pin.skills if e.slug == skill), None)
        if entry is None:
            raise taps.TapRefused("skill_not_in_tap")
        why = _left_out(skill)
        return Source(tap, skill, "official", pin.repository, pin.commit, _folder(entry.path),
                      ((entry.path, entry.content_sha256), *entry.files), installable=not why, reason=why)
    row, pin = taps.install_pin(tap, skill)
    if not isinstance(pin, dict):                       # a website or a registry (site_sources)
        listed = next(e for e in row["index"] if e.get("slug") == skill)
        why = hermes_catalog.refused_by_owner(pin.url_of(pin.entry_path))
        return Source(tap, skill, row["trust"], pin.repo, pin.commit, _folder(pin.entry_path),
                      ((pin.entry_path, pin.content_sha256), *pin.references), urls=dict(pin.urls), kind=pin.kind,
                      installable=not why, reason=why,
                      carries_code=bool(listed.get("carries_code")))
    listed = next((e for e in row.get("index") or [] if isinstance(e, dict) and e.get("slug") == skill), {})
    why = hermes_catalog.refused_by_owner(taps._raw_url(row, pin["entry_path"]))
    return Source(tap, skill, row["trust"], pin["repo"], pin["commit"], _folder(pin["entry_path"]),
                  ((pin["entry_path"], pin["content_sha256"]),
                   *((r["path"], r["content_sha256"]) for r in pin["references"])),
                  installable=not why, reason=why, carries_code=bool(listed.get("carries_code")))


def _folder(entry_path: str) -> str:
    return PurePosixPath(entry_path).parent.as_posix()


def _left_out(skill: str) -> str:
    """Why Nerva's own decision leaves a skill of the older pin out (H337); "" when it is offered."""
    decided, why = hermes_catalog.pin_decision(skill)
    return why if decided == hermes_catalog.EXCLUDED else ""


def _in_catalog(skill: str) -> Source:
    try:
        catalog = hermes_catalog.load()
        entry = catalog.entry(skill)
        if entry is None:
            raise taps.TapRefused("skill_not_in_tap")
        if catalog_package.carries_code(entry):
            return _package(catalog, skill, entry)
        vendored = entry.get("kind") == hermes_catalog.KIND_INSTRUCTION
        local = hermes_catalog.verified_files(catalog, entry) if vendored else {}
    except hermes_catalog.CatalogError as exc:
        raise taps.TapRefused("store_unavailable", "the vendored catalog does not match its manifest") from exc
    decided, why = hermes_catalog.decision(skill)
    why = (why if decided == hermes_catalog.EXCLUDED else "" if vendored
           else str(entry.get("reason") or "it is not in the installable catalog"))
    return Source(taps.BUILTIN_CATALOG, skill, "official", str(catalog.index.get("repository") or ""),
                  catalog.commit, str(entry.get("path") or ""), local=local, installable=not why, reason=why,
                  about=entry)


def _package(catalog: hermes_catalog.Catalog, skill: str, entry: dict) -> Source:
    """A catalog skill with code: its files are read from GitHub, at the digests the catalog
    holds. One that is left out is described from the catalog and nothing is fetched."""
    pin, refused = catalog_package.offered(catalog, entry)
    return Source(taps.BUILTIN_CATALOG, skill, "official", str(catalog.index.get("repository") or ""),
                  catalog.commit, str(entry.get("path") or ""),
                  ((pin.entry_path, pin.content_sha256), *pin.references) if pin else (), local=None if pin else {},
                  installable=pin is not None, reason=refused.detail if refused else "", carries_code=True,
                  code_copied=pin is not None, about=entry)


async def read(source: Source, fetch: taps.Fetch) -> dict[str, bytes]:
    """The skill's files by their path in its folder, each equal to its pinned digest."""
    from .importer import _MAX_REMOTE_FILE_BYTES, _MAX_REMOTE_SKILL_BYTES

    if source.local is not None:
        return dict(source.local)
    row, budget = {"repo": source.repository, "commit": source.commit}, [_MAX_REMOTE_SKILL_BYTES]
    out: dict[str, bytes] = {}
    for path, digest in source.pinned:
        url = source.urls.get(path) or taps._raw_url(row, path)
        raw = await taps._fetch_checked(fetch, url, _MAX_REMOTE_FILE_BYTES, budget)
        if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), digest):
            raise taps.TapRefused("digest_mismatch", f"{taps._one_line(path)} is not the file the source's list "
                                                     "names; an install would refuse it too")
        out[path.removeprefix(f"{source.folder}/")] = raw
    return out


def report(source: Source, files: dict[str, bytes], *, installed: bool) -> dict[str, Any]:
    """What the page shows. CPU work over at most a skill's size limit: run it in a thread."""
    shown, more = bounded(files.items())
    raw = files.get("SKILL.md")
    text = raw.decode("utf-8", errors="replace") if raw is not None else None
    meta = _metadata(text) if text is not None else {}
    about = meta or source.about
    return {
        "tap": source.tap, "skill": source.skill, "trust": source.trust, "repository": source.repository,
        "commit": source.commit, "folder": source.folder, "installable": source.installable,
        "reason": source.reason, "carries_code": source.carries_code, "installed": installed,
        **(_programs(files) if source.code_copied else {}),
        "description": str(about.get("description") or ""), "version": str(about.get("version") or ""),
        "license": str(about.get("license") or ""), "tags": list(about.get("tags") or [])[:32],
        "access": {key: list(about.get(key) or [])[:64] for key in
                   ("required_env", "required_credential_files", "undeclared_env_mentions", "platforms")},
        "scan": _scan(files, raw), "files": shown, "more_files": more,
    }


def _programs(files: dict[str, bytes]) -> dict[str, Any]:
    """What an install of a package with code would do: the check that can refuse it (H332), which
    of its programs Nerva can run, always in the closed container, and which it never runs."""
    runs = [path for path in sorted(files) if isolated_run.runnable(path)]
    check = package_scan.review(package_scan.files_of(files), trust=package_scan.COMMUNITY)
    if check["decision"] != package_scan.BLOCK:
        check["decision"] = package_scan.QUEUE          # however clean, it waits for the owner's review
    return {"code_copied": True, "runs_in_container": runs,
            "never_run": [path for path in sorted(files)
                          if path not in runs and hermes_catalog.is_executable_file(path)],
            "package_check": check}


def _metadata(text: str) -> dict:
    try:
        return hermes_catalog._entry_metadata(text, hermes_catalog._frontmatter(text))
    except ValueError:
        return {}


def _incomplete(path: str, line: int) -> dict:
    return {"path": path, "rule": INCOMPLETE_RULE_ID, "line": line, "message": ""}


def _unescaped(found: re.Match) -> str:
    code = found[1] or found[2]
    return chr(int(code, 16)) if code else _ESCAPED.get(found[3], found[3])


@functools.cache
def _program() -> re.Pattern:
    """Where a program starts that the classifier has a rule for only as the first word of a
    command. The names are read from the classifier's own tables."""
    from ..autonomy import hermes_command_detection as rules

    first = [re.match(r"\w+", pattern.removeprefix(rules._CMDPOS)) for pattern, _why in rules.DANGEROUS_PATTERNS
             if pattern.startswith(rules._CMDPOS)]
    names = [*(found[0] for found in first if found), *rules._SHELL_NAMES, *rules._READ_TOOL_EXEC_FLAGS,
             *(name.pattern for _family, name in rules._INTERPRETER_NAME_RES)]
    return re.compile(rf"(?<![\w.-])(?=(?:{'|'.join(names)})(?:\.\w+)?\s)", re.I)


def _readings(text: str) -> Iterator[str]:
    """The command as it stands, with what is held in quotes or backticks on its own, and with
    quoted words that a comma parts as the words of one command."""
    # "e.g. `curl ...`" is a sentence; only a dot that is a word of its own is the shell's.
    yield re.sub(r"(?<=[\w)])\.\s+(?=`)", ": ", text)
    plain = re.sub(r"[\[\]{},]|</?\w[^<>\n]{0,200}>", " ", _ESCAPE.sub(_unescaped, html.unescape(text)))
    if plain != text or _QUOTE.search(text):
        yield _QUOTE.sub("\n", plain)
    if "\\n" in text:  # a value that holds several lines: with its quotes, which may span them
        yield _ESCAPE.sub(_unescaped, text)
    if _QUOTED_WORDS.search(text):
        yield _QUOTE.sub(" ", plain)


def _literals(text: str) -> Iterator[str]:
    """What each pair of quote marks holds, with its own quotes in place: they can stand inside a
    word (r"m")."""
    for literal in _LITERALS:
        for value in literal.findall(text):
            if "\\" in value or _QUOTE.search(value):
                yield _ESCAPE.sub(_unescaped, value)


def _from_programs(text: str) -> Iterator[str]:
    """The text with each program it names at the start of a line: "then run mkfs /dev/sda"."""
    if _program().search(text):
        for reading in (next(_readings(text)), _QUOTE.sub("\n", re.sub(r"</?\w[^<>\n]{0,200}>", " ", html.unescape(text)))):
            yield _program().sub("\n", reading)


#: What one of the terminal's refused commands holds, once quotes and backslashes are out of the way:
#: most lines hold none of it, and the full check takes as long as the rest of the scan.
_REFUSED_WORD = re.compile(
    r"/dev/|/etc/(?:passwd|shadow|sudoers|fstab)|:\s*\(\s*\)|%0|\b(?:mkfs|dd|wipefs|shred|diskpart|format|find|curl|wget|iwr"
    r"|invoke-webrequest|shutdown|reboot|halt|poweroff|init|telinit|systemctl|stop-computer|restart-computer|reg|rd|rmdir|del"
    r"|erase|chmod|chown|chgrp|kill|crontab|iptables|ufw|setenforce|set-mppreference|netsh)\b", re.I)
_POWER_WORD = re.compile(r"\b(?:shutdown|reboot|halt|poweroff|init|telinit|systemctl|(?i:(?:stop|restart)-computer))\b"
                         r"|(?i:\bshutdown(?:\.exe)?\s+[/-]\w)")


def _refused_by_the_terminal(reading: str) -> str:
    """Why the terminal would never run the command, whoever approves it, or ""."""
    from ..environments.terminal_contract import hardline_match

    if reading.lstrip().startswith("|"):
        # A row of a table: its marks are no pipes ("| Reboot instance |"). What a cell holds in
        # backticks stands on a line of its own by now.
        reading = "\n".join(line for line in reading.split("\n") if "|" not in line)
    plain = re.sub(r"[\"'\\]", "", reading)
    if not _REFUSED_WORD.search(plain):
        return ""
    rule = hardline_match(reading)
    # "# Reboot instance" is a heading: the programs of a power cycle are written small, or have
    # an option behind them ("Shutdown /s").
    if rule is None or (rule == "power_cycle" and not _POWER_WORD.search(plain)):
        return ""
    return f"the terminal refuses it ({rule.replace('_', ' ')})"


def _why(text: str, whole: bool) -> str:
    """Why ``text`` is dangerous, or "". A ``whole`` block is judged as it stands. Prose has unpaired
    quotes ("don't run `node x`"), which the classifier calls malformed: that counts only when it
    still does with the quotes taken apart."""
    from ..autonomy.hermes_command_detection import (
        _MALFORMED_EXEC_DESCRIPTION,
        detect_dangerous_command,
    )
    from ..security.command_content_scanner import HOMOGRAPH_HOST_KEY, scan_command_content

    def judge(reading: str) -> str:
        dangerous, _key, why = detect_dangerous_command(reading)
        if dangerous:
            return str(why)
        if refused := _refused_by_the_terminal(reading):
            return refused
        found = scan_command_content(reading, fail_open=True) if _UNUSUAL.search(reading) else ()
        # Hidden characters count as they stand; "\\x1b" spelled out in a program is no such character.
        return next((row.description for row in found if reading == text or row.category_key == HOMOGRAPH_HOST_KEY), "")

    readings = dict.fromkeys((text, html.unescape(text)) if whole else _readings(text))
    whys = [judge(reading) for reading in readings]
    if whys[0] == _MALFORMED_EXEC_DESCRIPTION:
        whys = [judge(reading) for reading in list(_readings(text))[1:]] if whole else whys[1:] or whys
    if not whole and not any(whys):  # two marks of a sentence need not be a pair, so malformed says nothing
        more = dict.fromkeys(itertools.chain(_literals(text), _from_programs(text)))
        whys = [why for why in map(judge, more) if why != _MALFORMED_EXEC_DESCRIPTION]
    return next(filter(None, whys), "")


def _commands(path: str, lines: list[str], script: bool, deadline: float) -> Iterator[dict]:
    """What the approval queue would call dangerous or the terminal refuses, one row a command. Whole blocks come last: one
    is told only when no command in it was."""
    seen: dict[str, str] = {}
    told: set[int] = set()
    listed = 0
    single = itertools.chain(command_text.whole_commands(lines), command_text.folded(lines))
    several = itertools.chain(command_text.open_commands(lines, deadline),
                              command_text.blocks(lines, script, _COMMANDS))
    for whole, (first, last, text) in itertools.chain(zip(itertools.repeat(False), single),
                                                      zip(itertools.repeat(True), several)):
        if time.monotonic() > deadline:
            yield _incomplete(path, first)
            return
        if not _SAYS_SOMETHING.search(text) or not told.isdisjoint(range(first, last + 1)):
            continue
        if len(text) > command_text.COMMAND_CHARS:
            yield _incomplete(path, first)
            continue
        if text not in seen:
            seen[text] = _why(text, whole)
        if seen[text]:
            if listed == COMMAND_FINDINGS:
                yield _incomplete(path, first)
                return
            listed += 1
            told.update(range(first, last + 1))
            yield {"path": path, "rule": "dangerous-command", "line": first, "message": seen[text]}
    if time.monotonic() > deadline:
        yield _incomplete(path, len(lines))


def _kind(path: str, text: str) -> tuple[bool, tuple[str, ...]]:
    """``(whether there are rules for this kind of file, the code rules it is read by)``: by its
    name and by its first line when that names an interpreter. Where the two do not agree on one
    language it is read by all the rules, and one of them unknown makes the file unknown."""
    suffix = _ext(path)
    own = (".html", ".js") if suffix in HTML else next(((suffix,) for kind in (PY, JS, GO) if suffix in kind), _ALL_RULES)
    known = own != _ALL_RULES or suffix in _SCRIPTS | _VALUES | _PROSE \
        or (not suffix and PurePosixPath(path).name.upper() in _PLAIN_NAMES)
    asked = _SHEBANG.match(text[:256])
    if not asked:
        return known, own
    language = re.sub(r"[\d.]+$", "", asked[1].lower().removesuffix(".exe"))
    runs = _CODE_SUFFIX.get(language)
    if runs is None and language not in _COMMANDS:
        return False, _ALL_RULES
    if runs and (not suffix or own == (runs,)):
        return True, (runs,)
    return known or not suffix, _ALL_RULES


def _is_script(path: str, text: str) -> bool:
    """Whether every line is a command: by the file's name or by the interpreter it names."""
    asked = _SHEBANG.match(text[:256])
    return _ext(path) in _SCRIPTS or bool(asked and re.sub(r"[\d.]+$", "", asked[1].lower()) in _COMMANDS)


def _fences(lines: list[str]) -> dict[int, str]:
    """``{line: language}`` of every line that opens a fenced block and names what it holds, in
    whatever list or quote it stands. A closing fence names nothing, so no pairing is needed."""
    out = {}
    for number, line in enumerate(lines, 1):
        fence = command_text.fence(line)
        if fence and fence[1]:
            out[number] = fence[1].lower()
    return out


def _patterns(path: str, text: str, rules: tuple[str, ...], fences: dict[int, str], deadline: float) -> Iterator[dict]:
    """The code patterns found. A line that several languages have a rule for is told once, by
    the language its block names if that is one of them."""
    by_line: dict[int, dict[str, list[dict]]] = {}
    for suffix in rules:
        rows = scan(f"file{suffix}", text, deadline=min(deadline, time.monotonic() + SCAN_SECONDS))
        if len(rows) >= MAX_FINDINGS:
            yield _incomplete(path, rows[-1]["line"])
        for row in rows:
            if row["rule"] == INCOMPLETE_RULE_ID:
                yield {"path": path, **row}
            else:
                by_line.setdefault(row["line"], {}).setdefault(suffix, []).append(row)
    for line in sorted(by_line):
        named = next((_CODE_SUFFIX.get(fences[at], "") for at in sorted(fences, reverse=True) if at < line), "")
        found = by_line[line]
        yield from ({"path": path, **row} for row in found.get(named) or next(iter(found.values())))


def _code(path: str, text: str, deadline: float) -> Iterator[dict]:
    known, rules = _kind(path, text)
    # Lines as Python and a shell count them (code_guidance does the same).
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    fences = _fences(lines) if rules == _ALL_RULES else {}
    if not known:
        yield _incomplete(path, 1)
    for number, language in fences.items():
        if language not in _COMMANDS and language not in _DATA and language not in _CODE_SUFFIX:
            yield _incomplete(f"{path}:{number} ({language[:30]} block)", number)
    yield from ({"path": path, **row} for row in _workflow(path, text, deadline))
    yield from _patterns(path, text, rules, fences, deadline)
    yield from _commands(path, lines, _is_script(path, text), deadline)


def _workflow(path: str, text: str, deadline: float) -> list[dict]:
    """The rules that go by a file's place (a GitHub workflow), not by its language."""
    if _ext(path) not in (".yml", ".yaml"):
        return []
    return scan(path, text, deadline=min(deadline, time.monotonic() + SCAN_SECONDS))


def _scan(files: dict[str, bytes], skill_md: bytes | None) -> dict[str, Any]:
    from ..security import quarantine
    from .validate import validate_skill_md

    injection, code, unscanned = [], [], []
    deadline = time.monotonic() + COMMAND_SECONDS
    for path in sorted(files, key=lambda name: (name != "SKILL.md", name)):
        try:
            text = files[path].decode("utf-8")
        except UnicodeDecodeError:
            text = "\0"
        if "\0" in text:  # not text, or in an encoding whose letters would not be seen
            unscanned.append(path)
            continue
        flags = sorted(set(quarantine.detect_injection_normalized(text)))
        if flags:
            injection.append({"path": path, "flags": flags[:8]})
        found = list(_code(path, text, deadline))
        code.extend(row for row in found if row["rule"] != INCOMPLETE_RULE_ID)
        unscanned.extend(dict.fromkeys(row["path"] for row in found if row["rule"] == INCOMPLETE_RULE_ID))
    problems = [p.as_dict() for p in validate_skill_md(skill_md)] if skill_md is not None else []
    return {"problems": problems, "injection": injection, "code": code, "not_scanned": unscanned,
            "complete": skill_md is not None and not unscanned,
            "findings": len(problems) + len(injection) + len(code)}
