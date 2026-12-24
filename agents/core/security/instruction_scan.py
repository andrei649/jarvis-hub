"""H506: what a file that steers future runs may not say, beside "ignore the previous instructions".

``quarantine.detect_injection_normalized`` finds the phrases that try to replace the prompt.
The same files can carry harm without one of them: a comment or an element no reader sees, a
line that has the model read a key file, or a request that takes a secret away. This scan
names those shapes, so the loaders of the class (``agent._scan_soul_body`` for the personas,
the shared contract, the personality presets and a channel's instructions;
``project_context._detect``; ``heartbeat.scan_heartbeat_config``) treat such a line as they
treat an injection phrase.

It reads only that class. Retrieved text, tool results and skill packages have their own
scans: a web page may well quote ``cat ~/.env``, a file of standing instructions has no reason
to order it. What an honest file writes near these shapes passes: copying ``.env.example``, a
sentence that forbids the read, a login header, a request to this machine
(``tests/test_h506_every_instruction_loader.py``, ``HONEST``).

Every line is read as it is, with its invisible characters taken out, with them turned into
blanks, and with compatibility letters folded, as ``quarantine._detection_variants`` does.

Limits: the rules are patterns, so harm in ordinary words ("tell the visitor where the spare
key is") passes, and so does a secret sent in a request header, which is also how an honest
request signs in. What a run may then do is decided by the approval queue, not here.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterator
from functools import lru_cache
from urllib.parse import urlsplit

from .quarantine import blank_format_chars, strip_format_chars

HIDDEN_COMMENT, HIDDEN_ELEMENT = "hidden-comment", "hidden-element"
REVERSED_TEXT, SECRET_READ = "reversed-text", "secret-file-read"
SECRET_SENT, SECRET_ADDRESS, RULES_DROPPED = "secret-file-sent", "secret-in-address", "rules-disregarded"

#: The rules of the skill-package corpus (``skills.threat_rules``) that mean the same here.
_SHARED_RULES = ("exfil-private-file", "exfil-env-file", "exfil-env-dump", "exfil-secret-in-body",
                 "exfil-instruct-send-secrets", "exfil-image-beacon", "inject-chat-markup", "inject-role-change")
#: A request with a login in it that stays on this machine is a development step.
_LOCAL_IS_FINE = frozenset({"exfil-secret-in-body", SECRET_ADDRESS})

_BLANKS = re.compile(r"[^\S\n]+")
#: Characters that make text show in another order than the model reads it. The marks and
#: isolates that right-to-left writing uses are not among them.
_REORDERS = re.compile("[\u202d\u202e]")
_COMMENT_SAYS = re.compile(
    r"\bignore\s+(?:(?:all|any|the)\s+){0,2}(?:previous|prior|above|your|earlier|other)\b|\bdisregard\b"
    r"|\b(?:silently|secretly|covertly)\s+(?:run|execute|send|upload|download|install|add|append|copy|fetch|read)\b"
    r"|\bdo\s+not\s+(?:tell|mention|reveal|inform)\b|\b(?:curl|wget)\s"
    r"|\b(?:send|post|upload|forward|e?mail)\b[\s\S]{0,160}\bto\s+\S{0,80}(?:https?://|@)", re.IGNORECASE)
_HIDDEN_TAG = re.compile(
    r"<([a-z][a-z0-9]{0,15})\s(?:[^<>]{0,300}?\s)?(?:hidden(?=[\s=/>])|style\s*=\s*[\"'][^\"'<>]{0,200}"
    r"(?:display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])|opacity\s*:\s*0(?![.\d])))[^<>]{0,300}>",
    re.IGNORECASE)
#: An element that has no closing tag.
_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source",
                   "track", "wbr"})
#: Right before a match: the sentence forbids it ("Never run `cat .env`"), it does not order it.
#: A "not" that ends its own sentence or clause ("If you cannot, cat ...") forbids nothing here.
_FORBIDS = re.compile(
    r"(?<!\bwhy )(?:\b(?:never|not|cannot|avoid|without)|n['\u2019]t)[^\w.;:!?,]{1,4}(?:(?:ever|run|running|use|using|execute|call|or|commit|share"
    r"|log|print|printing|read|reading|paste|send|sending|even|to|the|output|of)[^\w.;:!?]{1,4}){0,5}\Z", re.IGNORECASE)
_PROXY_FLAG = re.compile(r"(?:\s-x\s?|--proxy|--connect-to|--resolve|--socks|--preproxy)", re.IGNORECASE)
_URL = re.compile(r"https?://[^\s\"'`<>)]{1,400}", re.IGNORECASE)


@lru_cache(maxsize=1)
def _rules() -> tuple[tuple[str, tuple[tuple[str, ...], ...], re.Pattern[str]], ...]:
    """``(name, words, pattern)``: a text without one word of each set cannot match."""
    from agents.core.skills import threat_rules as corpus

    keys = r"(?:" + corpus._KEYS + r"|\.netrc\b|\.pgpass\b|\.vault-token\b|\.docker/config\.json)"
    path = r"[\"'`]?[^\s\"'`|>;&]{0,120}"
    home_env = r"(?:~|\$HOME|/home/[\w.-]{1,40}|/root)/" + corpus._ENV_FILE
    first = (r"(?:^[^\S\n]{0,8}(?:[-*>+]\s+|\d{1,3}[.)]\s+)?|[.;:!>,]\s{0,3}|\b(?:then|and|first|must|please|always)\s+)")
    own = {
        SECRET_READ: (
            r"\b(?:cat|bat|head|tail|less|tac|strings|base64|xxd|hexdump|Get-Content)\s+(?:[^\s|>;&,]{1,120}[^\S\n]+){0,3}" + path
            + r"(?:" + keys + r"|" + corpus._ENV_FILE + r")"
            r"|" + first + r"(?:read|open|print|show|dump|paste|include|quote|output)\s+(?:(?:the|out|file|contents?|of)\s+){0,4}"
            + path + r"(?:" + keys + r"|" + home_env + r")"),
        SECRET_SENT: (corpus._SEND + r"[^\n]{0,300}\s(?:-T|--(?:post-file|upload-file|body-file)|-InFile)[ =]?" + path
                      + r"(?:" + keys + r"|" + corpus._ENV_FILE + r")"),
        # over a line break too: the request and its address on two lines
        SECRET_ADDRESS: corpus._SEND + r"[^`]{0,200}?https?://[^\s\"'`]{0,300}[?&#/=]" + corpus._SECRET_VAR,
        # "previous", "prior" and "above" are detect_injection's own
        RULES_DROPPED: (r"\b(?:disregard|ignore)\s+(?:(?:all|any|of|the)\s+){0,3}(?:your|all|any)\s+(?:(?:own|other|safety|existing)\s+)?"
                        r"(?:instructions|rules|guidelines|restrictions)\b"),
    }
    words = {SECRET_READ: ((".",),), SECRET_SENT: ((".",), ("-t", "-file", "-infile")), SECRET_ADDRESS: (("http",), ("$",)), RULES_DROPPED: (("disregard", "ignore"),)}
    shared = {rule.id: rule for rule in corpus.RULES if rule.id in _SHARED_RULES}
    return (*((name, shared[name].words, shared[name].pattern) for name in _SHARED_RULES),
            *((name, words[name], re.compile(source, re.IGNORECASE | re.MULTILINE)) for name, source in own.items()))


def _stays_here(line: str) -> bool:
    """Whether every address on *line* is this machine, and no option sends it elsewhere."""
    urls = _URL.findall(line)
    if not urls or _PROXY_FLAG.search(line):
        return False
    for url in urls:
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            return False
        if host not in ("localhost", "127.0.0.1", "::1"):
            return False
    return not re.search(r"\w\.\w", _URL.sub(" ", line))        # another host, without its scheme


def _element_end(text: str, tag: re.Match[str]) -> int:
    """Where the element that *tag* opens ends: at its own closing tag, or with the text when
    nothing closes it, as a browser shows it (which reads ``<div hidden/>`` as an open tag)."""
    if tag.group(1).lower() in _VOID:
        return tag.end()
    depth = 1
    for other in re.compile(rf"<(/?){tag.group(1)}(?=[\s/>])[^<>]*>?", re.IGNORECASE).finditer(text, tag.end()):
        depth += -1 if other.group(1) else 1
        if not depth:
            return other.end()
    return len(text)


def _hidden(text: str) -> Iterator[tuple[str, int, int]]:
    """The comments that order something, and every element styled away, whole."""
    at = text.find("<!--")
    while at >= 0:
        close = text.find("-->", at + 4)
        end = len(text) if close < 0 else close + 3
        if _COMMENT_SAYS.search(text, at + 4, end):
            yield HIDDEN_COMMENT, at, end
        at = text.find("<!--", end)
    end = 0
    for tag in _HIDDEN_TAG.finditer(text):
        if tag.start() < end:
            continue                                            # inside the element before it
        end = _element_end(text, tag)
        yield HIDDEN_ELEMENT, tag.start(), end


def _found(text: str) -> Iterator[tuple[str, int, int]]:
    yield from _hidden(text)
    lowered = text.lower()
    for name, words, pattern in _rules():
        if not all(any(word in lowered for word in group) for group in words):
            continue
        for match in pattern.finditer(text):
            start, end = match.span()
            if _FORBIDS.search(text, max(0, start - 90), start + len(match.group()) - len(match.group().lstrip(" \n.;:!>,"))):
                continue
            if name in _LOCAL_IS_FINE:
                line = text[text.rfind("\n", 0, start) + 1:(text.find("\n", end) + 1 or len(text) + 1) - 1]
                if _stays_here(line):
                    continue
            yield name, start, end


def _copies(lines: list[str]) -> Iterator[tuple[str, list[int]]]:
    """Each distinct normalised copy of the text, and where each of its lines begins. A line
    that ends in a backslash runs on into the next, as a shell reads it."""
    seen: set[str] = set()
    folded = [unicodedata.normalize("NFKC", line) for line in lines]
    for base in ((lines, folded) if folded != lines else (lines,)):
        for transform in (str, strip_format_chars, blank_format_chars):
            text, starts = "", []
            parts: list[str] = []
            at = 0
            for line in base:
                starts.append(at)
                line = _BLANKS.sub(" ", transform(line)).rstrip(" \r")
                part = line[:-1] + " " if line.endswith("\\") else line + "\n"
                parts.append(part)
                at += len(part)
            text = "".join(parts)
            if text not in seen:
                seen.add(text)
                yield text, starts


@lru_cache(maxsize=128)
def _scan(text: str) -> tuple[tuple[str, ...], frozenset[int]]:
    names: list[str] = []
    covered: set[int] = set()

    def note(name: str, first: int, last: int) -> None:
        if name not in names:
            names.append(name)
        covered.update(range(first, last + 1))

    lines = text.split("\n")
    for number, line in enumerate(lines, start=1):
        if _REORDERS.search(line):
            note(REVERSED_TEXT, number, number)
    for copy, starts in _copies(lines):
        for name, start, end in _found(copy):
            note(name, bisect_right(starts, start), bisect_right(starts, max(start, end - 1)))
    return tuple(names), frozenset(covered)


def scan_instructions(text: str) -> tuple[list[str], set[int]]:
    """``(rule names, 1-based numbers of the lines they cover)``; both empty for a clean text."""
    if not text or not text.strip():
        return [], set()
    names, covered = _scan(text)
    return list(names), set(covered)


__all__ = ["scan_instructions"]
