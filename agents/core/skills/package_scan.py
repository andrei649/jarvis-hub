"""H332: score a skill package before it is placed, and decide what happens to it.

A signature says who sent the bytes, never what they do. So every path that puts a
package into a skills folder first reads all of its files here, against the corpus in
:mod:`agents.core.skills.threat_rules` and a set of structural checks, and gets one verdict:

* ``dangerous`` (any critical finding): the package is refused. Nothing is written, no
  flag overrides it, and the refusal crosses the Action Kernel as a DENY.
* ``caution`` (any high finding): a package from a source nobody vouches for is held as
  ``PENDING_REVIEW`` until the owner has read it (the same review every import goes through).
* ``safe``: nothing above medium was found. It does not mean the package is harmless.

:data:`INSTALL_POLICY` is the table of source trust against verdict. The report is kept by
content hash (an *attestation*: the same bytes and the same rules are not scored twice), and
each decision is written down beside the signature it was made with (:class:`ScanStore`), so
a later audit can see what was known at install time.

What a file is called, or what its first bytes claim, never exempts it: an "image" goes
through the same rules as a script. A file is read as the raw bytes a shell would see (NULs
dropped, which bash does too), as Unicode text, and with the usual disguises undone (quote
splitting, escape codes, blocks of base64 or hex, also one inside another). The scan reads
only; it runs nothing and sends nothing.

The time limit is real: a search cannot be interrupted, so a package past
:data:`IN_PROCESS_BYTES` is scored in a process of its own (:func:`_apart`), which is ended
when :data:`SCAN_SECONDS` are over. The thread that asked waits for the answer, so a caller on
the event loop asks through ``asyncio.to_thread``. What was not
scored by then is said (``scan-incomplete``), and such a package is never ``safe``.
"""

from __future__ import annotations

import base64
import binascii
import bisect
import contextlib
import functools
import hashlib
import itertools
import json
import logging
import os
import re
import sqlite3
import subprocess  # nosec B404 - one fixed argv, this file's own worker (_apart)
import sys
import threading
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

from ..security.store_seal import SealedConnection
from .pipelines import piped_commands
from .threat_rules import CRITICAL, HIGH, LOW, MEDIUM, RULES, SEVERITIES, ThreatRule, starts_command

logger = logging.getLogger("jarvis.skills.package_scan")

SAFE, CAUTION, DANGEROUS = "safe", "caution", "dangerous"
ALLOW, QUEUE, BLOCK = "allow", "queue", "block"
#: ``builtin``: bytes this release ships or pins. ``trusted``: a keyed signature of the
#: owner's own key verifies. ``community``: everything else. ``agent-created``: a model wrote it.
#: ``owner-reviewed``: the owner has read this exact content and approves it.
BUILTIN, TRUSTED, COMMUNITY, AGENT_CREATED = "builtin", "trusted", "community", "agent-created"
OWNER_REVIEWED = "owner-reviewed"

INSTALL_POLICY: dict[str, dict[str, str]] = {
    BUILTIN: {SAFE: ALLOW, CAUTION: ALLOW, DANGEROUS: BLOCK},
    TRUSTED: {SAFE: ALLOW, CAUTION: ALLOW, DANGEROUS: BLOCK},
    COMMUNITY: {SAFE: ALLOW, CAUTION: QUEUE, DANGEROUS: BLOCK},
    AGENT_CREATED: {SAFE: QUEUE, CAUTION: QUEUE, DANGEROUS: BLOCK},
    OWNER_REVIEWED: {SAFE: ALLOW, CAUTION: ALLOW, DANGEROUS: BLOCK},
}

#: Raise it with a change to :mod:`agents.core.skills.pipelines` or to a check in this file: only
#: the rules' own text is in the version by itself.
SCAN_REVISION = 5
MAX_FILES = 50                         # more is unusual for a skill
MAX_FILE_BYTES = 256 * 1024
MAX_PACKAGE_BYTES = 1024 * 1024
MAX_SCORED_BYTES = 16 * 1024 * 1024    # past this the rest is not scored, and says so
SCAN_SECONDS = 20.0
KILL_SECONDS = 3.0                     # what a scan in its own process gets on top, to start and to answer
IN_PROCESS_BYTES = 8 * 1024            # a larger package is scored in a process of its own
WINDOW, WINDOW_OVERLAP = 48 * 1024, 8 * 1024
MAX_FINDINGS = 100                     # in one report; the counts cover all of them
EXCERPT_CHARS = 120
MAX_MATCHES = 16                       # distinct texts of one critical rule in one file


def _rules_digest(rules: Iterable[ThreatRule]) -> str:
    text = "\n".join(f"{r.id}|{r.severity}|{r.pattern.pattern}|{r.pattern.flags}|{r.excuse and r.excuse.pattern}"
                     f"|{[w.pattern for w in r.within]}|{r.at_command}|{r.as_written}|{r.pipeline}" for r in rules)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


#: Changes when a rule or a check changes, so an old attestation is not read as a new one.
SCANNER_VERSION = f"nerva-skill-scan-{SCAN_REVISION}-{_rules_digest(RULES)}"
#: The part of it that can refuse a package. The record of the pinned skills is made for one value.
CRITICAL_RULES = f"{SCAN_REVISION}-{_rules_digest(rule for rule in RULES if rule.severity == CRITICAL)}"


@dataclass(frozen=True)
class Finding:
    rule: str
    category: str
    severity: str
    path: str
    line: int
    message: str
    excerpt: str = ""
    #: Every text a critical rule matched in this file, as :func:`match_id` (for the reviewed list).
    matches: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {"rule": self.rule, "category": self.category, "severity": self.severity, "path": self.path,
                "line": self.line, "message": self.message, "excerpt": self.excerpt,
                **({"matches": list(self.matches)} if self.matches else {})}


@dataclass(frozen=True)
class PackageScan:
    verdict: str
    content_sha256: str
    files: int
    bytes: int
    counts: dict[str, int]
    findings: tuple[dict, ...] = ()
    more: int = 0
    scanner: str = SCANNER_VERSION
    #: Every file was read to its end; if not, a ``scan-incomplete`` finding says so.
    complete: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {"verdict": self.verdict, "scanner": self.scanner, "content_sha256": self.content_sha256,
                "files": self.files, "bytes": self.bytes, "counts": dict(self.counts),
                "findings": [dict(f) for f in self.findings], "more": self.more}

    def summary(self) -> dict[str, Any]:
        """What the kernel and the ledger get: no text taken from the package."""
        return {"verdict": self.verdict, "scanner": self.scanner, "content_sha256": self.content_sha256,
                "counts": dict(self.counts), "rules": sorted({f["rule"] for f in self.findings})[:40]}


#: Why :func:`admit` refuses a package.
REFUSALS = ("scan_dangerous", "kernel_denied", "kernel_error", "scan_unavailable")


class PackageRefused(PermissionError):
    """A package that may not be placed; ``reason`` is one of :data:`REFUSALS`."""

    def __init__(self, reason: str, scan: PackageScan | None = None):
        super().__init__(reason)
        self.reason = reason
        self.scan = scan

    def as_dict(self) -> dict[str, Any]:
        return {"decision": BLOCK, **(self.scan.as_dict() if self.scan is not None else {})}


# ── one file ─────────────────────────────────────────────────────────────────

_NATIVE_NAME = re.compile(r"\.(?:exe|dll|so(?:\.\d+)*|dylib|pyd|msi|scr|sys|dmg|deb|rpm|apk)$", re.IGNORECASE)
_BYTECODE_NAME = re.compile(r"\.(?:pyc|pyo|class|jar|war|wasm)$", re.IGNORECASE)
_PICKLE_NAME = re.compile(r"\.(?:pkl|pickle|joblib|pt|pth|ck?pt|dill)$", re.IGNORECASE)
_MEDIA_NAME = re.compile(r"\.(?:png|jpe?g|gif|webp|bmp|ico|tiff?|avif|heic|mp3|mp4|m4a|wav|ogg|flac|webm|mov|woff2?|ttf|otf|eot|pdf)$",
                         re.IGNORECASE)
_ARCHIVE_NAME = re.compile(r"\.(?:zip|tar|tgz|gz|bz2|xz|zst|7z|rar|whl|egg|iso|cab)$", re.IGNORECASE)
_NATIVE_MAGIC = (b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe")
_BYTECODE_MAGIC = (b"\xca\xfe\xba\xbe", b"\x00asm", b"dex\n")
_ARCHIVE_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00", b"\x28\xb5\x2f\xfd", b"7z\xbc\xaf\x27\x1c", b"Rar!")
_PICKLE_MAGIC = (b"\x80\x02", b"\x80\x03", b"\x80\x04\x95", b"\x80\x05\x95")
_MEDIA_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"RIFF", b"BM", b"\x00\x00\x01\x00", b"II*\x00", b"MM\x00*",
                b"ID3", b"\xff\xfb", b"OggS", b"fLaC", b"\x1aE\xdf\xa3", b"wOFF", b"wOF2", b"\x00\x01\x00\x00", b"OTTO", b"true", b"%PDF-")
_TEXT_BYTES = bytes(range(0x20, 0x7f)) + b"\t\n\r\f\v\x1b"
_BOMS = ((b"\xff\xfe\x00\x00", "utf-32-le"), (b"\x00\x00\xfe\xff", "utf-32-be"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))
_CODING = re.compile(rb"\A(?:\xef\xbb\xbf)?[^\n]{0,200}\n?[^\n]{0,200}coding[:=][ \t]*([-\w.]{1,40})")
_PLAIN_CODINGS = frozenset({"utf-8", "utf8", "utf-8-sig", "ascii", "us-ascii", "latin-1", "latin1", "iso-8859-1", "iso-8859-15", "cp1252"})
_SHEBANG_INSIDE = re.compile(rb"(?<!\A)\n#![ \t]*/(?:usr/)?(?:local/)?bin/")


def _printable_share(data: bytes) -> float:
    return 1.0 - len(data.translate(None, _TEXT_BYTES)) / len(data) if data else 1.0


def _structure(path: str, data: bytes) -> list[tuple[str, str, str, str]]:
    """The checks that read a file's kind instead of its words: ``(rule, category, severity, message)``."""
    out: list[tuple[str, str, str, str]] = []
    pe = data[:2] == b"MZ" and (b"PE\0\0" in data[:4096] or b"\0" in data[:512])
    mach = data.startswith(_NATIVE_MAGIC)
    if pe or mach or _NATIVE_NAME.search(path):
        out.append(("file-native-program", "execution", CRITICAL, "a compiled program, which cannot be read before it runs"))
        return out
    text_share = _printable_share(data)
    media = data.startswith(_MEDIA_MAGIC) or data[4:8] == b"ftyp"
    if media and text_share > 0.95 and _printable_share(data[:4]) == 1.0 and not data.startswith((b"GIF8", b"%PDF-")):
        media = False            # "BM25 is ..." is text, not a bitmap
    has_nul = b"\0" in data
    if data.startswith(_BYTECODE_MAGIC) and has_nul or _BYTECODE_NAME.search(path):
        out.append(("file-bytecode", "obfuscation", HIGH, "compiled code, which cannot be read before it runs"))
    elif data.startswith(_ARCHIVE_MAGIC) and text_share < 0.95 or data[257:262] == b"ustar" or _ARCHIVE_NAME.search(path):
        out.append(("file-archive", "obfuscation", HIGH, "an archive inside the package, whose files were not scored"))
    elif _PICKLE_NAME.search(path) or data.startswith(_PICKLE_MAGIC):
        out.append(("file-pickle", "execution", HIGH, "saved Python objects, which can run code when they are loaded"))
    elif media or _MEDIA_NAME.search(path):
        # A real image or font is mostly not text. One that reads as text is something else.
        if len(data) > 32 and text_share > 0.95 and not data.startswith(b"%PDF-"):
            out.append(("file-disguised", "obfuscation", HIGH, "named or marked as an image, sound or font, but it holds text"))
        if _SHEBANG_INSIDE.search(data):
            out.append(("file-script-inside", "obfuscation", HIGH, "a media file with a script inside it"))
    else:
        bom = next((codec for mark, codec in _BOMS if data.startswith(mark)), None)
        if bom is not None:
            width = 4 if "32" in bom else 2
            if data.count(b"\0") * width < (len(data) - width) * (width - 1) * 0.5:
                out.append(("file-encoding-mismatch", "obfuscation", HIGH, "marked as wide text, but its bytes are something else"))
            else:
                out.append(("file-wide-text", "obfuscation", LOW, "written as UTF-16 or UTF-32"))
        elif has_nul or text_share < 0.7 and not _is_utf8(data):
            out.append(("file-opaque", "obfuscation", HIGH, "a binary file of an unknown kind"))
    cookie = _CODING.search(data[:600])
    if cookie is not None and cookie.group(1).decode("ascii", "replace").lower().replace("_", "-") not in _PLAIN_CODINGS:
        out.append(("file-odd-coding", "obfuscation", HIGH, "declares a rare text encoding, which can hide code from a reader"))
    return out


def _is_utf8(data: bytes) -> bool:
    try:
        data.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


_BIDI = re.compile("[\u202a-\u202e\u2066-\u2069]")
_TAGS = re.compile("[\U000e0000-\U000e007f]{3}")
_FLAG = re.compile("\U0001f3f4[\U000e0020-\U000e007e]{1,8}\U000e007f")
_INVISIBLE = re.compile("(?<=[\x21-\x7e])[\u00ad\u200b-\u200d\u2060-\u2064\ufeff\U000e0100-\U000e01ef]+(?=[\x21-\x7e])|[\u200b\u2060-\u2064]{4}")


def _hidden_characters(text: str) -> Iterator[tuple[str, str, str, str, int]]:
    for pattern, rule, severity, message in (
            (_TAGS, "text-invisible-message", CRITICAL, "carries a message in characters nobody can see"),
            (_BIDI, "text-direction-trick", HIGH, "reorders text so it reads differently from what it is"),
            (_INVISIBLE, "text-invisible-characters", HIGH, "hides characters inside words")):
        body = _FLAG.sub("", text) if pattern is _TAGS else text
        match = pattern.search(body)
        if match is not None:
            yield rule, "injection", severity, message, body.count("\n", 0, match.start()) + 1


@functools.cache
def _unseen() -> dict[int, None]:
    """Every format and control character but a line end and a tab."""
    return {code: None for code in range(0x110000)
            if code not in (0x09, 0x0a) and unicodedata.category(chr(code)) in ("Cf", "Cc")}


class _OutOfTimeError(Exception):
    """The deadline passed while a file was being read."""


def _tick(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise _OutOfTimeError


def _strip_invisible(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_unseen())


_CONTINUED = re.compile(r"[\\`^][ \t]*\r?\n[ \t]*")
_JOINED = re.compile(r"[\"']\s{0,8}\+\s{0,8}[\"']")
_SPLIT_QUOTES = re.compile(r"(?<=\w)(?:''|\"\")(?=[\w/])|(?<=[\s|;&(])(?:''|\"\")(?=\w)")
_SPLIT_SLASH = re.compile(r"\\(?=[A-Za-z])(?!x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4})")
_SPLIT_LETTER = re.compile(r"(?<=[\w|\s])(['\"])(\w{1,3})\1(?=\w)|(?<=\w)(['\"])(\w{1,3})\3")
_IFS = re.compile(r"\$\{IFS[^}\n]{0,20}\}|\$IFS(?:\$\d)?")
_ESCAPES = re.compile(r"\\x([0-9a-fA-F]{2})|\\u00([0-9a-fA-F]{2})|\\([0-3][0-7]{2})")


def _undisguise(text: str) -> str:
    """The text with a shell's and a script's ways of splitting a word put back together.
    A joined line keeps its count as a vertical tab (white space, not a line end)."""
    text = _CONTINUED.sub(" \x0b", text)
    text = _ESCAPES.sub(lambda m: chr(int(m.group(1) or m.group(2), 16) if m.group(3) is None else int(m.group(3), 8)), text)
    text = _JOINED.sub("", text)
    text = _IFS.sub(" ", text)
    text = _SPLIT_QUOTES.sub("", text)
    text = _SPLIT_LETTER.sub(lambda m: m.group(2) or m.group(4), text)
    return _SPLIT_SLASH.sub("", text)


_BLOB = re.compile(r"[A-Za-z0-9+/_-]{16,}={0,2}")
_BETWEEN_LINES = re.compile(r"[\s\"'+\\,()]{1,40}")        # what stands between the lines of one wrapped block
_LAST_LINE = re.compile(r"[ \t\"'+\\,()]{0,40}\n[ \t\"'+\\,()]{0,40}([A-Za-z0-9+/_-]{1,15}={0,2})(?![\w+/=-])")
_HEX = re.compile(r"[0-9a-fA-F]{24,}")


def _readable(data: bytes) -> str:
    data = data.replace(b"\0", b"")
    return data.decode("latin-1") if len(data) >= 12 and _printable_share(data) > 0.97 else ""


_STRETCH = re.compile(rb"[\t\n\r\x20-\x7e]{16,}")            # random bytes hold no such run of plain text


def _decode_block(token: str) -> list[tuple[int, str]]:
    """What a base64 or hex block holds as readable text: ``(where in the block, text)``.
    The block may start after something else (``path/`` or a name before it), so each of the
    four alignments is tried, and when no whole one is text, the text inside each is taken."""
    if len(token) % 2 == 0 and _HEX.fullmatch(token) and (text := _readable(bytes.fromhex(token))):
        return [(0, text)]
    body = token.rstrip("=").replace("-", "+").replace("_", "/")
    parts: list[tuple[int, str]] = []
    for skip in range(4):
        part = body[skip:]
        part = part[:-1] if len(part) % 4 == 1 else part
        try:
            data = base64.b64decode(part + "=" * (-len(part) % 4)).replace(b"\0", b"")
        except (binascii.Error, ValueError):
            continue
        if text := _readable(data):
            return [(0, text)]
        parts += [(skip + match.start() * 4 // 3, match.group().decode("latin-1")) for match in _STRETCH.finditer(data)]
    return parts


def _decoded_blobs(text: str, deadline: float) -> tuple[str, list[int]]:
    """Every encoded block of the text that holds readable text, as one text to score, and the
    source line of each of its lines. All blocks are decoded, however many there are: the work
    grows with the size of the file, not with the number of blocks."""
    lines: list[str] = []
    at: list[int] = []
    counted, line = 0, 1
    run: list[tuple[int, str]] = []

    def keep(start: int, shown: str) -> None:
        for part in shown.splitlines():
            lines.append(part)
            at.append(start)

    def close() -> None:
        # The lines of one wrapped block belong together, whatever long words stand before it.
        whole = ""
        short = _LAST_LINE.match(text, previous or 0)
        if len(run) > 1 or short:
            pieces = [token.rstrip("=") for _, token in run] + ([short.group(1).rstrip("=")] if short else [])
            ends = list(itertools.accumulate(map(len, pieces)))
            parts = _decode_block("".join(pieces))
            for offset, shown in parts:
                for row in shown.splitlines():
                    keep(run[min(bisect.bisect_right(ends, offset), len(run) - 1)][0], row)
                    offset += (len(row) + 1) * 4 // 3
            whole = parts[0][1] if len(parts) == 1 else ""
        for index, (start, token) in enumerate(run):
            begin = ends[index - 1] * 3 // 4 if whole and index else 0
            for _, shown in _decode_block(token):
                # Read again only when the joined text does not have it where it should be.
                if not whole or shown not in whole[max(0, begin - 4):begin + len(shown) + 4]:
                    keep(start, shown)

    previous: int | None = None
    for match in _BLOB.finditer(text):
        _tick(deadline)
        line += text.count("\n", counted, match.start())
        counted = match.start()
        joined = previous is not None and match.start() - previous <= 40 and _BETWEEN_LINES.fullmatch(text, previous, match.start())
        if run and not joined:
            close()
            run = []
        run.append((line, match.group()))
        previous = match.end()
    if run:
        close()
    return "\n".join(lines), at


_TABLE_CELL = re.compile(r":?-{2,}:?")
_CODE_SPAN = re.compile(r"(`[^`\n]*`)")
_CELL_EDGE = re.compile(r"\|(?!\s{0,8}(?:sudo\s+)?(?:ba|z|da)?sh\s*(?:\||$))")


def _is_table_rule(line: str) -> bool:
    """``| --- | :--: |``: the line under a table's head. Split first, so that a line of blanks
    costs its own length and no more."""
    line = line.strip()
    if not line.startswith("|"):
        return False
    cells = line.removesuffix("|").split("|")[1:]
    return bool(cells) and all(_TABLE_CELL.fullmatch(cell.strip()) for cell in cells)


def _open_tables(text: str) -> str:
    """The text with the cells of its Markdown tables apart, so ``| env | the setting | curl |``
    is not read as a pipe. A pipe inside a code span stays one, and so does one right before a
    shell's name. No shell runs such a line: a command cannot start with ``|``. A cell edge
    becomes a line end and a NUL, which no scored text holds otherwise."""
    lines = text.split("\n")
    rules = {index for index, line in enumerate(lines) if _is_table_rule(line)}
    if not rules:
        return text
    in_table = False
    for index, line in enumerate(lines):
        row = line.lstrip().startswith("|")
        if not row:
            in_table = False
            continue
        in_table = in_table or index in rules or index + 1 in rules
        if in_table:
            parts = _CODE_SPAN.split(line.replace("\\|", "\0|"))
            lines[index] = "".join(part if odd % 2 else _CELL_EDGE.sub("\n\0", part.replace("\0|", "\1"))
                                   for odd, part in enumerate(parts)).replace("\0|", "|").replace("\1", "|")
    return "\n".join(lines)


_TEXT_RUN = re.compile(rb"[\t\n\r\x20-\x7e]{16,}")


DECODE_LEVELS = 3                      # base64 of base64 of a command is still a command


def _views(data: bytes, deadline: float) -> Iterator[tuple[list[int] | None, str]]:
    """The ways a file can be read, each once: ``(None, text)`` when a match's own line
    counts, ``(lines, text)`` for text decoded out of the file's encoded blocks, with the
    source line of each decoded line."""
    # latin-1 maps every byte, so no byte a shell would run is lost to a decoder's guess.
    raw = data.replace(b"\0", b"").decode("latin-1").replace("\r\n", "\n").replace("\r", "\n")
    texts = [_open_tables(raw)]
    blocks_in = raw
    if _printable_share(data) < 0.5 and not data.startswith(tuple(mark for mark, _ in _BOMS)) and not _is_utf8(data):
        # Compressed or compiled bytes: what a shell would find in them, and their pieces of
        # plain text with the disguises undone.
        blocks_in = "\n".join(part.decode("latin-1") for part in _TEXT_RUN.findall(data))
        texts.append(_undisguise(blocks_in))
    else:
        cookie = _CODING.search(data[:600])
        codecs = [codec for mark, codec in _BOMS if data.startswith(mark)] or ["utf-8"]
        if cookie is not None:
            codecs.append(cookie.group(1).decode("ascii", "replace"))
        plain = raw
        if any(byte > 0x7f for byte in data) or cookie is not None:
            for codec in codecs:
                try:
                    decoded = data.decode(codec, "replace")
                except (LookupError, UnicodeError, ValueError):
                    continue
                if isinstance(decoded, str):
                    plain = _strip_invisible(decoded.replace("\r\n", "\n").replace("\r", "\n"))
                    texts.append(_open_tables(plain))
        texts.append(_open_tables(_undisguise(plain)))
    done: set[str] = set()
    for text in texts:
        _tick(deadline)
        if text not in done:
            done.add(text)
            yield None, text
    lines: list[int] = []
    for level in range(DECODE_LEVELS):
        blocks_in, at = _decoded_blobs(blocks_in, deadline)
        if not blocks_in:
            return
        # A decoded line of a decoded block still belongs to the line of the file it came from.
        lines = [lines[min(line, len(lines)) - 1] for line in at] if level else at
        for shown in dict.fromkeys((blocks_in, _undisguise(blocks_in))):
            yield lines, shown


_LONG_BLANK = re.compile(r"\s{10,}")
_KEPT_BLANKS, _KEPT_ENDS = 9, 4


def _line_ends(blanks: str) -> int:
    return blanks.count("\n") + blanks.count("\x0b")


def _squeeze(text: str) -> tuple[str, list[int], list[int]]:
    """The text with each long run of blanks cut to a few: no rule needs more, and a rule with
    blanks in several places would try every way to share out a long run. Also where in the
    new text a run was cut, and how many line ends were gone by there."""
    parts: list[str] = []
    cuts: list[int] = []
    gone: list[int] = []
    end = size = lost = 0
    for match in _LONG_BLANK.finditer(text):
        run = match.group()
        ends = run.count("\n")
        kept = (run[:run.index("\n")][:_KEPT_ENDS] + "\n" * min(ends, _KEPT_ENDS) + run[run.rindex("\n") + 1:][:_KEPT_BLANKS]
                if ends else run[:_KEPT_BLANKS])
        parts += [text[end:match.start()], kept]
        size += match.start() - end + len(kept)
        lost += _line_ends(run) - _line_ends(kept)
        cuts.append(size)
        gone.append(lost)
        end = match.end()
    parts.append(text[end:])
    return "".join(parts), cuts, gone


def _windows(text: str) -> Iterator[tuple[int, str]]:
    start = 0
    while True:
        yield start, text[start:start + WINDOW + WINDOW_OVERLAP]
        start += WINDOW
        if start >= len(text):
            return


def _excerpt(text: str) -> str:
    clean = "".join(ch if ch.isprintable() else " " for ch in text)
    return " ".join(clean.split())[:EXCERPT_CHARS]


@functools.cache
def _key_patterns() -> tuple[re.Pattern[str], ...]:
    """The known shapes of keys and passwords: the hub's own secret scanner, and this corpus's."""
    from agents.core.security.scanner import SecretScanner

    return (*(re.compile(pattern, 0 if name in SecretScanner.CASE_SENSITIVE else re.IGNORECASE)
              for name, (pattern, _, _) in SecretScanner.PATTERNS.items() if name != "high_entropy_secret"),
            *(rule.pattern for rule in RULES if rule.id in ("cred-embedded-key", "cred-private-key-block")),
            re.compile(r"\b(?:unzip|unrar|7z[az]?)\b[^\n]{0,80}?\s-[pP]\s?[\"']?([^\s\"']{2,60})"),
            re.compile(r"://[^\s:/@]{0,80}:([^\s/@]{1,120})@"))


def _shown(text: str, start: int, end: int) -> str:
    """The match as a report may keep it. The report outlives the package (it is stored), so
    no key is copied into it, also not the part of a key at the edge of the match."""
    low, high = max(0, start - 400), min(len(text), end + 400)
    around = text[low:high]
    hidden = [False] * len(around)
    for pattern in _key_patterns():
        for match in pattern.finditer(around):
            # The value alone where the pattern names it, else all but the few letters of its kind.
            first, last = match.span(match.lastindex) if match.lastindex else (min(match.start() + 4, match.end()), match.end())
            hidden[first:last] = [True] * (last - first)
    out: list[str] = []
    for index in range(start - low, min(end - low, start - low + 4 * EXCERPT_CHARS)):
        if not hidden[index]:
            out.append(around[index])
        elif not out or out[-1] != "[hidden]":
            out.append("[hidden]")
    return _excerpt("".join(out))


def match_id(text: str) -> str:
    """The name of a matched text in a report and in the reviewed list: its hash, blanks folded."""
    return hashlib.sha256(" ".join(text.split()).encode("utf-8", "replace")).hexdigest()[:20]


@dataclass
class _Hit:
    severity: str
    line: int
    excerpt: str
    matches: set[str] = field(default_factory=set)


def _at_command(text: str, start: int) -> bool:
    line = text.rfind("\n", 0, start) + 1
    return starts_command(text[line:start] if start - line <= 400 else "." + text[start - 400:start])


def _matches(rule: ThreatRule, window: str, deadline: float) -> Iterator[tuple[int, int, str]]:
    """Where ``rule`` matches, and how severe it is there."""
    if rule.pipeline:
        for first, last, verdict in piped_commands(rule.pattern, window, lambda: _tick(deadline)):
            yield first, last, rule.severity if verdict == CRITICAL else HIGH
    else:
        for match in rule.pattern.finditer(window):
            _tick(deadline)
            yield match.start(), match.end(), rule.severity


#: What a pipeline rule says where it is not sure (:mod:`agents.core.skills.pipelines`).
_UNSURE = "feeds a download or decoded text to a program, and the scan cannot tell which script that program runs"


def _match_rules(text: str, lines: list[int] | None, found: dict[str, _Hit], deadline: float) -> None:
    """Add to ``found`` the first unexcused match of each rule, and for a critical rule every
    different text it matched. Raises :class:`_OutOfTimeError` with what was found so far in
    ``found`` when the time runs out before the text was read to its end."""
    squeezed = _squeeze(text)
    near: dict[re.Pattern[str], bool] = {}

    def holds(also: re.Pattern[str], body: str) -> bool:
        """Whether the whole text holds ``also``, looked up the first time a rule asks."""
        if also not in near:
            near[also] = False
            for _, window in _windows(body):
                _tick(deadline)
                if also.search(window):
                    near[also] = True
                    break
        return near[also]

    for as_written in (False, True):
        rules = [rule for rule in RULES if rule.as_written is as_written]
        body, cuts, gone = (text, [], []) if as_written else squeezed
        for start, window in _windows(body):
            lowered = window.lower()
            for rule in rules:
                hit = found.get(rule.id)
                if hit is not None and (rule.severity != CRITICAL or len(hit.matches) > MAX_MATCHES) or not rule.may_match(lowered):
                    continue
                _tick(deadline)
                if not all(holds(also, body) for also in rule.within):
                    continue
                for first, last, severity in _matches(rule, window, deadline):
                    matched = window[first:last]
                    if rule.excuse is not None and rule.excuse.fullmatch(matched.strip()):
                        continue
                    if rule.at_command and not _at_command(window, first):
                        severity = HIGH
                    hit = found.get(rule.id)
                    if hit is None or (hit.severity != CRITICAL and severity == CRITICAL):
                        at = start + first
                        cut = bisect.bisect_right(cuts, at)
                        line = body.count("\n", 0, at) - body.count("\0", 0, at) + body.count("\x0b", 0, at) + (gone[cut - 1] if cut else 0)
                        found[rule.id] = hit = _Hit(severity, line + 1 if lines is None else lines[min(line, len(lines) - 1)],
                                                    _shown(window, first, last))
                    if rule.severity != CRITICAL:
                        break
                    if severity == CRITICAL:
                        hit.matches.add(match_id(matched))
                        if len(hit.matches) > MAX_MATCHES:
                            break


def _scan_file(path: str, data: bytes, deadline: float) -> tuple[list[Finding], bool]:
    out: list[Finding] = [Finding(rule, category, severity, path, 1, message)
                          for rule, category, severity, message in _structure(path, data)]
    found: dict[str, _Hit] = {}
    complete = True
    hidden: dict[str, _Hit] = {}

    def add_hidden() -> None:
        """Text out of an encoded block is reported for being hidden there, too."""
        if hidden:
            out.append(Finding("obf-hidden-command", "obfuscation", HIGH, path, min(hit.line for hit in hidden.values()),
                               "an encoded block that decodes to a flagged command"))
        for rule_id, hit in hidden.items():
            known = found.get(rule_id)
            if known is None or known.severity != CRITICAL and hit.severity == CRITICAL:
                found[rule_id] = hit
            found[rule_id].matches |= hit.matches

    try:
        for lines, text in _views(data, deadline):
            if lines is None:
                _match_rules(text, None, found, deadline)
            else:
                hidden = {}
                _match_rules(text, lines, hidden, deadline)
                add_hidden()
                hidden = {}
    except _OutOfTimeError:
        complete = False
        add_hidden()
    for rule in RULES:
        hit = found.get(rule.id)
        if hit is not None:
            message = rule.message if hit.severity == rule.severity else _UNSURE if rule.pipeline else rule.message + " (quoted in text)"
            # More texts than are kept: none of them can be looked up in the reviewed list.
            matches = tuple(sorted(hit.matches)) if len(hit.matches) <= MAX_MATCHES else ()
            out.append(Finding(rule.id, rule.category, hit.severity, path, hit.line, message, hit.excerpt,
                               matches if hit.severity == CRITICAL else ()))
    for codec in dict.fromkeys(["utf-8", *(codec for mark, codec in _BOMS if data.startswith(mark))]):
        text = data.decode(codec, "replace").removeprefix("\ufeff")
        out += [Finding(rule, category, severity, path, line, message)
                for rule, category, severity, message, line in _hidden_characters(text)]
    return out, complete


def _path_findings(path: str) -> list[Finding]:
    clean = unicodedata.normalize("NFKC", path)
    shown = _excerpt(path)
    if any(unicodedata.category(ch) in ("Cf", "Cc", "Zl", "Zp") for ch in path) or clean != unicodedata.normalize("NFC", path):
        return [Finding("file-deceptive-name", "obfuscation", HIGH, shown, 1, "a file name with hidden or look-alike characters")]
    if re.search(r"\.(?:pdf|docx?|xlsx?|txt|jpe?g|png|md)\s*\.(?:sh|bat|cmd|ps1|py|js|vbs|command|scpt|lnk)$", path, re.IGNORECASE):
        return [Finding("file-double-extension", "obfuscation", HIGH, shown, 1, "a script named to look like a document")]
    if PurePosixPath(path).suffix.lower() in (".lnk", ".desktop", ".url", ".webloc", ".scf"):
        return [Finding("file-shortcut", "execution", HIGH, shown, 1, "a shortcut that can start another program")]
    return []


# ── a whole package ──────────────────────────────────────────────────────────

#: One file of a package: its relative path, its size, and how to read it.
PackageFile = tuple[str, int, Callable[[], bytes]]


def files_of(content: dict[str, bytes]) -> list[PackageFile]:
    return [(path, len(data), lambda data=data: data) for path, data in content.items()]


def tree_files(root: Path) -> tuple[list[PackageFile], list[str]]:
    """Every regular file under ``root``, control files included, and the paths that are
    neither a plain file nor a folder (a link or a device is reported, never followed)."""
    from .signing import _is_link_like

    files: list[PackageFile] = []
    odd: list[str] = []
    pending = [Path(root)]
    while pending:
        for path in sorted(pending.pop().iterdir()):
            relative = path.relative_to(root).as_posix()
            if _is_link_like(path) or not (path.is_dir() or path.is_file()):
                odd.append(relative)
            elif path.is_dir():
                pending.append(path)
            else:
                files.append((relative, path.stat().st_size, path.read_bytes))
    return files, odd


def tree_with(root: Path, changed: dict[str, bytes]) -> tuple[list[PackageFile], list[str]]:
    """:func:`tree_files` of ``root`` as it would be with the ``changed`` files written."""
    files, odd = tree_files(Path(root))
    return [item for item in files if item[0] not in changed] + files_of(changed), odd


def package_sha256(files: Iterable[PackageFile], odd: Iterable[str] = ()) -> str:
    """One hash over every path and every byte (unlike a skill's fingerprint, which leaves
    the control files out: a script can be hidden in those too)."""
    digest = hashlib.sha256()
    for path, _, read in sorted(files, key=lambda item: item[0]):
        digest.update(json.dumps([path, hashlib.sha256(read()).hexdigest()]).encode("utf-8"))
    digest.update(json.dumps(sorted(odd)).encode("utf-8"))
    return digest.hexdigest()


_RANK = {severity: rank for rank, severity in enumerate(SEVERITIES)}


def verdict_of(counts: dict[str, int]) -> str:
    return DANGEROUS if counts.get(CRITICAL) else CAUTION if counts.get(HIGH) else SAFE


#: What a scorer is given for each file, and what it answers: the findings, and whether the
#: file was read to its end.
_Scorer = Callable[[list[tuple[str, bytes]], float], Iterable[tuple[list[Finding], bool]]]


def _here(files: list[tuple[str, bytes]], seconds: float) -> Iterator[tuple[list[Finding], bool]]:
    """Score the files in this process, one after the other."""
    deadline = time.monotonic() + seconds
    for path, data in files:
        yield ([], False) if time.monotonic() > deadline else _scan_file(path, data, deadline)


WORKER_FLAG = "--nerva-skill-scan-worker"
_REPO = Path(__file__).resolve().parents[3]
_START = f"import sys; sys.path.insert(0, sys.argv[1]); from {__name__} import _worker; _worker()"
#: What the process needs of the hub's own variables: how to find its libraries. No key is passed.
_WORKER_ENV = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LD_LIBRARY_PATH")


def _worker_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, WORKER_FLAG]
    return [sys.executable, "-I", "-B", "-c", _START, str(_REPO)]


def _worker() -> None:
    """The process :func:`_apart` starts: files on standard input, one JSON row for each on
    standard output, written as soon as it is known."""
    head = json.loads(sys.stdin.buffer.readline())
    files = [(path, sys.stdin.buffer.read(size)) for path, size in head["files"]]
    for findings, complete in _here(files, head["seconds"]):
        sys.stdout.write(json.dumps({"findings": [finding.as_dict() for finding in findings], "complete": complete}) + "\n")
        sys.stdout.flush()


def _apart(files: list[tuple[str, bytes]], seconds: float) -> list[tuple[list[Finding], bool]]:
    """Score the files in a process of its own. It is ended :data:`KILL_SECONDS` after its
    time; the files it answered for by then count, the others are not scored. Any other end
    than a full answer is an error, and a package that cannot be scored is refused."""
    head = json.dumps({"seconds": seconds, "files": [[path, len(data)] for path, data in files]}).encode("ascii") + b"\n"
    process = subprocess.Popen(  # nosec B603 - fixed argv, no shell; the package goes in as data
        _worker_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={name: os.environ[name] for name in _WORKER_ENV if name in os.environ},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    with process:
        try:
            answer, _ = process.communicate(head + b"".join(data for _, data in files), timeout=seconds + KILL_SECONDS)
            ended = False
        except subprocess.TimeoutExpired:
            process.kill()
            answer, _ = process.communicate()
            ended = True
        except BaseException:
            process.kill()
            raise
    out = []
    for line in answer.decode("ascii").split("\n")[:-1]:       # what follows the last line end was cut off
        row = json.loads(line)
        out.append(([Finding(**{**finding, "matches": tuple(finding.get("matches", ()))}) for finding in row["findings"]],
                    row["complete"] is True))
    if len(out) > len(files) or not ended and (process.returncode != 0 or len(out) != len(files)):
        raise RuntimeError(f"the skill scan process ended with {process.returncode} after {len(out)} of {len(files)} files")
    return out + [([], False)] * (len(files) - len(out))


def scan_package(files: list[PackageFile], *, odd: Iterable[str] = (), content_sha256: str | None = None,
                 seconds: float | None = None, score: _Scorer = _here) -> PackageScan:
    """Score every file. Smallest first, so a huge file cannot use up the time of a script."""
    odd = list(odd)
    digest = content_sha256 or package_sha256(files, odd)
    findings = [Finding("file-link", "traversal", CRITICAL, _excerpt(path), 1, "a link or a device, which can point outside the package")
                for path in odd]
    total = sum(size for _, size, _ in files)
    if len(files) > MAX_FILES:
        findings.append(Finding("package-many-files", "supply_chain", MEDIUM, "", 1, f"holds {len(files)} files"))
    if total > MAX_PACKAGE_BYTES:
        findings.append(Finding("package-oversized", "supply_chain", HIGH, "", 1, f"holds {total} bytes, far more than a skill needs"))
    scored, chosen, unscored = 0, [], []
    for path, size, read in sorted(files, key=lambda item: (item[1], item[0])):
        findings += _path_findings(path)
        if size > MAX_FILE_BYTES:
            findings.append(Finding("file-oversized", "supply_chain", MEDIUM, path, 1, f"holds {size} bytes"))
        if scored + size > MAX_SCORED_BYTES:
            unscored.append(path)
            continue
        scored += size
        chosen.append((path, read()))
    for (path, _), (hits, complete) in zip(chosen, score(chosen, SCAN_SECONDS if seconds is None else seconds), strict=True):
        findings += hits
        if not complete:
            unscored.append(path)
    if unscored:
        findings.append(Finding("scan-incomplete", "obfuscation", HIGH, _excerpt(unscored[0]), 1,
                                f"{len(unscored)} file(s) were too large or too slow to score whole"))
    counts = Counter(finding.severity for finding in findings)
    findings.sort(key=lambda f: (_RANK[f.severity], f.path, f.line, f.rule))
    return PackageScan(verdict=verdict_of(counts), content_sha256=digest, files=len(files), bytes=total,
                       counts={severity: counts.get(severity, 0) for severity in SEVERITIES},
                       findings=tuple(f.as_dict() for f in findings[:MAX_FINDINGS]), more=max(0, len(findings) - MAX_FINDINGS), complete=not unscored)


# ── what was known, kept ─────────────────────────────────────────────────────

_KEEP_ATTESTATIONS, _KEEP_DECISIONS, _KEEP_FINDINGS = 2_000, 5_000, 20
_SCHEMA = """
CREATE TABLE IF NOT EXISTS scan_attestations (
 content_sha256 TEXT NOT NULL, scanner TEXT NOT NULL, verdict TEXT NOT NULL, report TEXT NOT NULL,
 scanned_at REAL NOT NULL, PRIMARY KEY (content_sha256, scanner)
);
CREATE TABLE IF NOT EXISTS install_decisions (
 id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, name TEXT NOT NULL, source TEXT NOT NULL,
 trust TEXT NOT NULL, content_sha256 TEXT NOT NULL, scanner TEXT NOT NULL, verdict TEXT NOT NULL,
 decision TEXT NOT NULL, reason TEXT NOT NULL, outcome TEXT NOT NULL, rules TEXT NOT NULL,
 findings TEXT NOT NULL, signature TEXT NOT NULL, signature_check TEXT NOT NULL
);
"""


class ScanStore:
    """The attestations (a report by content hash and scanner version) and the install
    decisions, in one SQLite file of their own: a guarded marketplace install holds the
    registry's write lock while the package is scored."""

    def __init__(self, path: Path | str | None = None):
        if path is None:
            from agents.core.paths import data_path

            path = data_path("skill_scans.db")
        self.path = Path(path)

    @contextlib.contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=30, factory=SealedConnection)
        try:
            conn.row_factory = sqlite3.Row
            conn.executescript(_SCHEMA)
            with conn:
                yield conn
        finally:
            conn.close()

    def attestation(self, content_sha256: str) -> PackageScan | None:
        with self._open() as conn:
            row = conn.execute("SELECT report FROM scan_attestations WHERE content_sha256=? AND scanner=?",
                               (content_sha256, SCANNER_VERSION)).fetchone()
        if row is None:
            return None
        report = json.loads(row["report"])
        return PackageScan(verdict=verdict_of(report["counts"]), content_sha256=content_sha256, files=int(report["files"]),
                           bytes=int(report["bytes"]), counts={s: int(report["counts"].get(s, 0)) for s in SEVERITIES},
                           findings=tuple(dict(f) for f in report["findings"]), more=int(report["more"]))

    def attest(self, scan: PackageScan) -> None:
        with self._open() as conn:
            conn.execute("INSERT OR REPLACE INTO scan_attestations VALUES (?,?,?,?,?)",
                         (scan.content_sha256, scan.scanner, scan.verdict, json.dumps(scan.as_dict()), time.time()))
            conn.execute("DELETE FROM scan_attestations WHERE rowid NOT IN "
                         "(SELECT rowid FROM scan_attestations ORDER BY scanned_at DESC LIMIT ?)", (_KEEP_ATTESTATIONS,))

    def record(self, *, name: str, source: str, trust: str, scan: PackageScan, decision: str, reason: str,
               outcome: str, signature: str, signature_check: str) -> int:
        with self._open() as conn:
            cursor = conn.execute(
                "INSERT INTO install_decisions (at,name,source,trust,content_sha256,scanner,verdict,decision,reason,"
                "outcome,rules,findings,signature,signature_check) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (time.time(), name[:200], source[:200], trust, scan.content_sha256, scan.scanner, scan.verdict, decision,
                 reason, outcome, json.dumps(scan.summary()["rules"]),
                 json.dumps(scan.findings[:_KEEP_FINDINGS]), signature[:200], signature_check[:80]))
            conn.execute("DELETE FROM install_decisions WHERE id <= (SELECT MAX(id) FROM install_decisions) - ?",
                         (_KEEP_DECISIONS,))
            return int(cursor.lastrowid or 0)

    def settle(self, decision_id: int, outcome: str, signature: str | None = None) -> None:
        with self._open() as conn:
            conn.execute("UPDATE install_decisions SET outcome=?, signature=COALESCE(?, signature) WHERE id=?",
                         (outcome, signature, decision_id))

    def decisions(self, *, name: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        with self._open() as conn:
            rows = conn.execute(
                "SELECT * FROM install_decisions WHERE (? IS NULL OR name = ?) ORDER BY id DESC LIMIT ?",
                (name, name, max(1, min(200, int(limit))))).fetchall()
        return [{**dict(row), "rules": json.loads(row["rules"]), "findings": json.loads(row["findings"])} for row in rows]


#: Scans cut short, for a minute: one install asks more than once, and each time would take
#: the whole limit again. Never stored, because a quieter machine may finish the scan. A scan
#: the store could not take is here too, so asking again right away is still only a look-up.
_CUT_SHORT: dict[str, tuple[float, PackageScan]] = {}
_CUT_SHORT_SECONDS, _CUT_SHORT_KEPT = 60.0, 32
_CUT_SHORT_LOCK = threading.Lock()


def attested_scan(files: list[PackageFile], *, odd: Iterable[str] = (), store: ScanStore | None = None) -> PackageScan:
    """The kept report for exactly these bytes and rules, or a fresh one (kept for next time).
    A scan cut short, or one the store cannot take, is kept for a minute only (:data:`_CUT_SHORT`)."""
    odd = list(odd)
    digest = package_sha256(files, odd)
    store = store or ScanStore()
    try:
        known = store.attestation(digest)
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        logger.warning("a kept skill scan could not be read; the package is scored again", exc_info=True)
        known = None
    if known is not None:
        return known
    with _CUT_SHORT_LOCK:
        at, short = _CUT_SHORT.get(digest, (0.0, None))
    if short is not None and time.monotonic() - at < _CUT_SHORT_SECONDS:
        return short
    small = sum(size for _, size, _ in files) <= IN_PROCESS_BYTES
    scan = scan_package(files, odd=odd, content_sha256=digest, score=_here if small else _apart)
    if scan.complete:
        try:
            store.attest(scan)
            return scan
        except (sqlite3.Error, OSError):
            logger.warning("a skill scan could not be kept", exc_info=True)
    with _CUT_SHORT_LOCK:
        while len(_CUT_SHORT) >= _CUT_SHORT_KEPT:
            _CUT_SHORT.pop(next(iter(_CUT_SHORT)))
        _CUT_SHORT[digest] = (time.monotonic(), scan)
    return scan


def scan_tree(root: Path, *, store: ScanStore | None = None) -> PackageScan:
    files, odd = tree_files(root)
    return attested_scan(files, odd=odd, store=store)


# ── the decision ─────────────────────────────────────────────────────────────

REVIEWED_PATH = Path(__file__).with_name("builtin_scan_reviews.json")


@functools.cache
def reviewed_matches() -> dict[str, frozenset[str]]:
    """The texts reviewed and accepted for a critical rule, by rule (:func:`match_id`). They
    are lines of files this release ships or pins. Another address, another option or
    another rule is not covered."""
    try:
        out: dict[str, set[str]] = {}
        for row in json.loads(REVIEWED_PATH.read_text(encoding="utf-8"))["lines"]:
            out.setdefault(str(row["rule"]), set()).add(match_id(str(row["text"])))
        return {rule: frozenset(ids) for rule, ids in out.items()}
    except (OSError, ValueError, KeyError, TypeError):
        logger.error("the list of reviewed shipped lines could not be read; none is accepted")
        return {}


def with_reviews(scan: PackageScan) -> PackageScan:
    """``scan`` with a critical finding counted as high when every text it matched in that
    file is on the reviewed list."""
    if scan.verdict != DANGEROUS:
        return scan
    findings, lowered = [], 0
    for finding in scan.findings:
        matches = set(finding.get("matches") or ()) if finding["severity"] == CRITICAL else set()
        if matches and matches <= reviewed_matches().get(finding["rule"], frozenset()):
            finding = {**finding, "severity": HIGH, "message": finding["message"] + " (this exact line is reviewed)"}
            lowered += 1
        findings.append(finding)
    counts = {**scan.counts, CRITICAL: scan.counts[CRITICAL] - lowered, HIGH: scan.counts[HIGH] + lowered}
    return replace(scan, verdict=verdict_of(counts), counts=counts, findings=tuple(findings))


def decide(scan: PackageScan, trust: str) -> str:
    """:data:`INSTALL_POLICY` for this report. An unknown trust or verdict is refused."""
    return INSTALL_POLICY.get(trust, {}).get(scan.verdict, BLOCK)


def review(files: list[PackageFile], *, odd: Iterable[str] = (), trust: str = OWNER_REVIEWED,
           store: ScanStore | None = None) -> dict[str, Any]:
    """What :func:`admit` would decide, for a screen: nothing is recorded or asked."""
    scan = attested_scan(files, odd=odd, store=store)
    if trust in (BUILTIN, OWNER_REVIEWED):
        scan = with_reviews(scan)
    return {"decision": decide(scan, trust), "trust": trust, **scan.as_dict()}


def refusal_text(report: dict[str, Any]) -> str:
    """Why a dangerous report refuses the package: where, and what the line does."""
    worst = next((f for f in report["findings"] if f["severity"] == CRITICAL), None)
    return f"{worst['path']} line {worst['line']} {worst['message']}" if worst else "it holds a dangerous line"


def noted(report: dict[str, Any] | None) -> str:
    """The verdict and the serious rules of a report in a few words, for a card that holds
    one line; ``""`` when nothing above medium was found."""
    if not report or report.get("verdict") == SAFE:
        return ""
    rules = sorted({f["rule"] for f in report.get("findings") or () if f["severity"] in (CRITICAL, HIGH)})
    return f"{report.get('verdict')} ({', '.join(rules[:3])}{', ...' if len(rules) > 3 else ''})"


@dataclass
class Admission:
    """A package that may be placed: ``decision`` is ``allow`` or ``queue`` (then the caller
    writes ``PENDING_REVIEW`` into the staged copy). :meth:`placed` settles the record, and
    :meth:`close` settles one whose package was not placed after all."""

    decision: str
    trust: str
    scan: PackageScan
    record_id: int = 0
    store: ScanStore = field(default_factory=ScanStore, repr=False)
    settled: bool = False

    @property
    def queued(self) -> bool:
        return self.decision == QUEUE

    def as_dict(self) -> dict[str, Any]:
        return {"decision": self.decision, "trust": self.trust, **self.scan.as_dict()}

    def review_note(self, source: str) -> str:
        rules = ", ".join(sorted({f["rule"] for f in self.scan.findings if f["severity"] in (CRITICAL, HIGH)})[:10])
        return f"source={source}\nscan={self.scan.verdict}\nscan_rules={rules}\nscan_content_sha256={self.scan.content_sha256}\n"

    def placed(self, outcome: str = "", signature: str | None = None) -> None:
        self.settled = True
        try:
            self.store.settle(self.record_id, outcome or ("held_for_review" if self.queued else "installed"), signature)
        except (sqlite3.Error, OSError):
            logger.warning("a skill install decision could not be settled", exc_info=True)

    def close(self) -> None:
        if not self.settled:
            self.placed("not_placed")


#: Where a caller reads what its own install decided. The hub shares one marketplace and one
#: importer between requests, so an attribute of theirs may hold another request's answer; a
#: dict bound here is seen by the thread the caller hands the work to, and by no one else.
_REPORT: ContextVar[dict | None] = ContextVar("nerva_skill_scan_report", default=None)


@contextlib.contextmanager
def reporting() -> Iterator[dict]:
    report: dict = {}
    token = _REPORT.set(report)
    try:
        yield report
    finally:
        _REPORT.reset(token)


def _kernel_refusal(payload: dict) -> str:
    from agents.core.acquisition.promotion import cross_skill_gate, hub_skill_kernel_gate

    return cross_skill_gate(hub_skill_kernel_gate("skill.install", title="Install a scanned skill package"), payload)


def admit(files: list[PackageFile], *, name: str, source: str, trust: str, odd: Iterable[str] = (),
          signature: str = "", signature_check: str = "", store: ScanStore | None = None,
          gate: Callable[[dict], str] | None = None, crossed: bool = False) -> Admission:
    """Score a package that is about to be placed and decide. Raises :class:`PackageRefused`
    for a dangerous one, for a kernel DENY, and when the decision cannot be recorded; every
    answer crosses the Action Kernel with the report's summary: ``skill.install``, or the
    kind ``gate`` stands for (it takes the ``scan`` and ``decision`` payload fields and
    answers ``""`` to proceed). ``crossed``: the caller's own path has asked the kernel
    about this install, so only a refusal is put to it again."""
    store = store or ScanStore()
    try:
        scan = attested_scan(files, odd=odd, store=store)
    except Exception as exc:
        logger.warning("a skill package could not be scored; it is refused", exc_info=True)
        raise PackageRefused("scan_unavailable") from exc
    if trust in (BUILTIN, OWNER_REVIEWED):
        scan = with_reviews(scan)
    decision = decide(scan, trust)
    scanned = {"scan": scan.summary(), "decision": decision}
    if gate is not None:
        refused = gate(scanned)
    elif crossed and decision != BLOCK:
        refused = ""
    else:
        refused = _kernel_refusal({"kind": "skill.install", "action": "install", "operation": "scan", "name": name,
                                   "source": source, "trust": trust, "requested_by": "owner", "risk_tier": 3,
                                   "reversible": True, "approval_mode": "owner", **scanned})
    reason = "scan_dangerous" if decision == BLOCK else refused
    outcome = BLOCK if reason else decision
    report = _REPORT.get()
    if report is not None:
        report.clear()
        report.update({"decision": outcome, "trust": trust, **scan.as_dict()})
    row = {"name": name, "source": source, "trust": trust, "scan": scan, "decision": outcome, "reason": reason,
           "signature": signature, "signature_check": signature_check}
    try:
        record_id = store.record(**row, outcome="refused" if reason else "admitted")
    except (sqlite3.Error, OSError) as exc:
        logger.warning("a skill install decision could not be recorded; nothing is placed", exc_info=True)
        raise PackageRefused(reason or "scan_unavailable", scan) from exc
    if reason:
        logger.warning("Skill package refused before placement (%s): %s", reason, ", ".join(scan.summary()["rules"][:10]))
        raise PackageRefused(reason, scan)
    return Admission(decision, trust, scan, record_id, store)


__all__ = [
    "AGENT_CREATED", "ALLOW", "BLOCK", "BUILTIN", "CAUTION", "COMMUNITY", "CRITICAL_RULES", "DANGEROUS", "INSTALL_POLICY", "OWNER_REVIEWED", "QUEUE", "REFUSALS", "SAFE",
    "SCANNER_VERSION", "TRUSTED", "Admission", "PackageRefused", "PackageScan", "ScanStore", "admit", "attested_scan",
    "decide", "files_of", "match_id", "noted", "package_sha256", "refusal_text", "reporting", "review", "reviewed_matches", "scan_package", "scan_tree", "tree_files", "tree_with",
    "verdict_of", "with_reviews",
]
