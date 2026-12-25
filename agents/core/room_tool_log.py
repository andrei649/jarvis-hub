"""D18: what a chat room keeps about the tool calls a turn completed.

A room is read by everyone in it and is copied to other hubs, so it records who completed
which tool, how it ended and a short summary of the answer, never what was asked. While a
room's turn runs, :func:`recording` holds that room's log in a context variable; the tool
loop reports each finished call through :func:`note`. A child agent's task copies the
context, so its calls reach the same log under the child's own id, also those a background
child completes after the reply.

A tool often repeats its arguments in its answer ("no booking for <name>"). The summary
therefore loses every word it shares with the arguments of any call the turn made so far,
its children's included (:func:`summary`), after the credential masks the audit log uses.
The escapes of JSON, web addresses and HTML are read first (:func:`_plain`). An argument put
in other words or encoded in another way cannot be told apart from the answer; unbroken runs
of 24 letters and digits or more, which is what a longer encoded one looks like, are dropped
for that reason.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import threading
import unicodedata
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import unquote

logger = logging.getLogger("jarvis.rooms")

SUMMARY_CHARS = 240
#: Calls one turn may add to a room; the next one adds a single line that says so.
MAX_CALLS_PER_TURN = 40
ARGUMENT = "[argument]"
ENCODED = "[encoded]"
PRIVATE_SUMMARY = "Not shown here: it read private notes or conversations."
UNCHECKED_SUMMARY = "Not shown here: the answer could not be checked for private text."
MORE_SUMMARY = "This turn completed more tool calls than a room lists."

_READ_CHARS = 4000          # of an answer; the summary is far shorter
_READ_ITEMS = 40
_READ_DEPTH = 6
_ARGUMENT_CHARS = 300_000   # of a whole turn; past these they cannot be compared in good time
_ARGUMENT_LEAVES = 2000

_WORD = re.compile(r"[^\W_]+")
_DIGITS = re.compile(r"\d(?:[\s().+/-]{0,2}\d){5,}")
#: A number written in groups: 1,500 or 1 500 for 1500.
_GROUPED = re.compile(r"(?<!\d)\d{1,3}(?:[,.'’ \u00a0\u202f]\d{3})+(?!\d)")
_JSON_ESCAPE = re.compile(r"\\+u([0-9a-fA-F]{4})")
_HTML_ESCAPE = re.compile(r"&(?:#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,30});")
_ENCODED_RUN = re.compile(r"[A-Za-z0-9+=]{24,}")
_REPEATED = re.compile(re.escape(ARGUMENT) + r"(?:(?:[^\w\[\]]|_){0,3}" + re.escape(ARGUMENT) + ")+")
_CODE = re.compile(r"[a-z0-9_]{1,64}")
_TOOL = re.compile(r"[A-Za-z0-9_.:-]{1,80}")
#: Their answers are pieces of other conversations (``chat_cloud_history`` holds the same three back).
_CONVERSATION_TOOLS = frozenset({"session_search", "search_memory", "memory_search"})


class _Unchecked(Exception):
    """The arguments cannot be compared with the answer, so the answer is not shown."""


def _fold(text: str) -> str:
    """*text* without case and accents: a service often answers "Bucuresti" for "București"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)).casefold()


def _plain(text: str) -> str:
    """*text* as a reader sees it: without the escapes of JSON, web addresses and HTML, and
    without the characters that show nothing. Both an argument and a key can hide in them."""
    if "\\" in text:
        text = _JSON_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text)
        text = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace")   # an emoji is two escapes
    if "%" in text:
        text = unquote(text)
    if "&" in text:
        text = _HTML_ESCAPE.sub(lambda m: html.unescape(m.group()), text)
    return unicodedata.normalize("NFC", "".join(c for c in text if unicodedata.category(c) != "Cf"))


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)


def _dense(word: str) -> bool:
    """A word of a script written without spaces: its parts are words too."""
    return any(ord(c) > 0x2E7F for c in word)


class _Asked:
    """The words of the arguments a turn's calls were given, to be taken out of the answers."""

    def __init__(self, *calls: Any) -> None:
        self.words: set[str] = set()
        self.long: set[str] = set()
        self.lengths: list[int] = []
        self.text = self.digits = ""
        self._chars = 0
        for arguments in calls:
            self.add(arguments)

    def add(self, arguments: Any) -> None:
        leaves: list[str] = []
        self._collect(arguments, leaves, top=True)
        self._chars += sum(map(len, leaves))
        if self._chars > _ARGUMENT_CHARS:
            raise _Unchecked
        words = {word for leaf in leaves for word in _WORD.findall(_fold(leaf))}
        words |= {_digits(number) for leaf in leaves for number in _GROUPED.findall(leaf)}
        self.words |= words
        self.text += " ".join(["", *map(_fold, leaves)])
        self.digits += " ".join(["", *map(_digits, leaves)])
        self.long |= {word for word in words if len(word) >= (2 if _dense(word) else 6)}
        self.lengths = sorted({len(word) for word in self.long})

    def _collect(self, value: Any, leaves: list[str], *, top: bool = False) -> None:
        if len(leaves) > _ARGUMENT_LEAVES:
            raise _Unchecked
        if isinstance(value, Mapping):
            for key, item in value.items():
                if not top:                  # a parameter's own name is the tool's word, not the caller's
                    leaves.append(str(key))
                self._collect(item, leaves)
        elif isinstance(value, (list, tuple)):
            for item in value:
                self._collect(item, leaves)
        elif value is not None and not isinstance(value, bool):
            text = unicodedata.normalize("NFC", str(value))
            leaves.append(text)
            if _plain(text) != text:
                leaves.append(_plain(text))

    def _holds(self, word: str) -> bool:
        word = _fold(word)
        if word in self.words or (len(word) >= (2 if _dense(word) else 4) and word in self.text):
            return True
        return any(word[at:at + size] in self.long
                   for size in self.lengths for at in range(len(word) - size + 1))

    def _mask_word(self, found: re.Match[str]) -> str:
        word = found.group()
        escaped = found.string[:found.start()].endswith("\\")     # the "n" of a written-out line break
        return ARGUMENT if self._holds(word) or (escaped and self._holds(word[1:])) else word

    def mask(self, text: str) -> str:
        text = _DIGITS.sub(lambda m: ARGUMENT if _digits(m.group()) in self.digits else m.group(), text)
        text = _GROUPED.sub(lambda m: ARGUMENT if _digits(m.group()) in self.words else m.group(), text)
        text = _WORD.sub(self._mask_word, text)
        text = text.replace(f"[{ARGUMENT}]", ARGUMENT)     # a mask of a mask, when "argument" was asked
        return _REPEATED.sub(ARGUMENT, _ENCODED_RUN.sub(ENCODED, text))


def _cut(value: Any, left: list[int], depth: int = 0) -> Any:
    """The start of an answer: at most :data:`_READ_CHARS` of text in all."""
    if isinstance(value, str):
        if value[:1] in ("{", "[") and len(value) <= _READ_CHARS:
            try:
                parsed = json.loads(value)
            except (ValueError, RecursionError):
                parsed = None
            if isinstance(parsed, (dict, list)):
                return _cut(parsed, left, depth + 1)
        room = max(0, left[0])
        left[0] -= len(value)
        if len(value) <= room:
            return _plain(value)
        # Half a key matches no mask: the run the cut falls in goes too.
        return _plain(re.sub(r"\S*\Z", "", value[:room]))
    if isinstance(value, (Mapping, list, tuple)):
        if depth >= _READ_DEPTH or left[0] <= 0:
            return "…"
        if isinstance(value, Mapping):
            return {_plain(str(key)[:80]): _cut(item, left, depth + 1) for key, item in list(value.items())[:_READ_ITEMS]}
        return [_cut(item, left, depth + 1) for item in value[:_READ_ITEMS]]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return type(value).__name__          # not JSON: named, never printed


def _masked(value: Any, asked: _Asked) -> Any:
    if isinstance(value, str):
        return asked.mask(value)
    if isinstance(value, dict):
        return {asked.mask(key): _masked(item, asked) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_masked(item, asked) for item in value]
    if value is None or isinstance(value, bool):
        return value
    text = str(value)
    masked = asked.mask(text)
    return value if masked == text else masked


def _is_private(tool: str, result: Any) -> bool:
    from .memory.second_brain import SECOND_BRAIN_TOOLS

    inner = result.get("result") if isinstance(result, Mapping) else None
    return (tool in SECOND_BRAIN_TOOLS or tool in _CONVERSATION_TOOLS
            or (isinstance(inner, Mapping) and inner.get("private") is True))


def _said(result: Mapping[str, Any]) -> dict[str, Any]:
    """An answer without what the room's row already says: the tool, and how it ended."""
    return {k: v for k, v in result.items() if k not in ("ok", "tool")
            and not (k == "reason" and isinstance(v, str) and _CODE.fullmatch(v))}


def summary(tool: str, asked: _Asked, result: Any) -> str:
    """One short line of what *tool* answered, without credentials and without a word that
    was *asked*."""
    from .security.log_redaction import scrub_record

    try:
        if _is_private(tool, result):
            return PRIVATE_SUMMARY
        body = result
        if isinstance(body, Mapping):
            body = _said(body)
            if set(body) == {"result"}:
                body = _said(body["result"]) if isinstance(body["result"], Mapping) else body["result"]
        body = _masked(scrub_record(_cut(body, [_READ_CHARS])), asked)
        if body in (None, "", {}, []):
            return ""
        text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False, default=str)
        text = " ".join("".join(c if c.isprintable() else " " for c in text).split())
        return text if len(text) <= SUMMARY_CHARS else text[:SUMMARY_CHARS - 1] + "…"
    except Exception:  # noqa: BLE001 - fail closed: the call is listed, its answer is not
        logger.warning("a room's tool summary could not be made", exc_info=True)
        return UNCHECKED_SUMMARY


def _outcome(status: str, asked: _Asked) -> str:
    """``ok`` or the machine reason of a failure. A handler's own wording is only ``failed``."""
    return status if status == "ok" or (_CODE.fullmatch(status) and asked.mask(status) == status) else "failed"


class _TurnLog:
    def __init__(self, add: Callable[..., Any]) -> None:
        self._add, self._count, self._closed = add, 0, False
        self._waiting: deque[Any] = deque()         # arguments not yet read, from any task
        self._asked: _Asked | None = _Asked()       # None: too much was asked to compare
        self._lock = threading.Lock()               # one call at a time, so the rows keep their order

    def asked(self, arguments: Any) -> None:
        self._waiting.append(arguments)

    def add(self, tool: str, result: Any, *, agent: str, child: str, status: str) -> None:
        with self._lock:
            self._count += 1
            if self._closed or self._count > MAX_CALLS_PER_TURN + 1:
                return
            try:
                if self._count > MAX_CALLS_PER_TURN:
                    self._add(agent="", child="", tool="", outcome="more", summary=MORE_SUMMARY)
                    return
                asked = self._read()
                self._add(agent=agent, child=child, tool=tool if _TOOL.fullmatch(tool) else "unknown tool",
                          outcome=_outcome(status, asked) if asked else "ok" if status == "ok" else "failed",
                          summary=summary(tool, asked, result) if asked else UNCHECKED_SUMMARY)
            except Exception as exc:  # noqa: BLE001 - e.g. the room was handed to another host meanwhile
                self._closed = True
                logger.warning("a room no longer takes this turn's tool results: %s", type(exc).__name__)

    def _read(self) -> _Asked | None:
        try:
            while self._waiting:
                arguments = self._waiting.popleft()
                if self._asked is not None:
                    self._asked.add(arguments)
        except (_Unchecked, RecursionError):
            self._asked = None
        return self._asked


_LOG: ContextVar[_TurnLog | None] = ContextVar("nerva_room_tool_log", default=None)


@contextmanager
def recording(add: Callable[..., Any]) -> Iterator[None]:
    """Give every tool call completed by the turn in this context, or by a child it starts,
    to *add* (``RoomStore.add_tool_result`` for one room)."""
    token = _LOG.set(_TurnLog(add))
    try:
        yield
    finally:
        _LOG.reset(token)


def asked(arguments: Any) -> None:
    """The turn in flight is about to make a call with *arguments*. Told before the call runs,
    so what a child of it answers is compared with them too."""
    log = _LOG.get()
    if log is not None:
        log.asked(arguments)


async def note(tool: Any, result: Any, *, agent: str, status: str) -> None:
    """One finished call of the turn in flight. Nothing outside a room's turn, and never an
    error into the turn. The checks and the write run off the event loop."""
    log = _LOG.get()
    if log is None:
        return
    from .subagents import current_spawn_id

    await asyncio.to_thread(log.add, str(tool or ""), result, agent=str(agent or ""),
                            child=current_spawn_id() or "", status=status)
