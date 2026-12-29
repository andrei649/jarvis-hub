"""Finding a key in what a request really sends (H254).

A client can put a key anywhere: the address, a header, a JSON or form field, an uploaded
part. So the built request is searched, not the arguments it was made from. A key is found as
plain text, percent-encoded, JSON-escaped, and in base64 (a ``Basic`` header). A key that a
client compresses, encrypts or signs with is not recognised.
"""

from __future__ import annotations

import asyncio
import base64
import re
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any
from urllib.parse import unquote_to_bytes

import httpx

#: A piece of a body over this size is searched on a worker thread.
LARGE = 256 * 1024
_ESCAPE = re.compile(rb"\\(?:u([0-9a-fA-F]{4})|([^u]))")
#: The most bytes one character of a key takes in a body (``\\u002b``).
_WIDEST = 6


async def find(parts: Sequence[bytes], ended: Mapping[str, str]) -> str | None:
    """:func:`carried`, without holding up the event loop for a large body."""
    if ended and sum(map(len, parts)) > LARGE:
        return await asyncio.to_thread(carried, parts, ended)
    return carried(parts, ended)


class CheckedStream(httpx.AsyncByteStream):
    """A body that is read only while it is sent (an upload, a generator), searched on its
    way out. The end of what was read is held back until the next piece shows that no key
    began there, so a key that is split over pieces does not get out either."""

    def __init__(self, inner: Any, ended: Mapping[str, str], stop: Callable[[str], None]) -> None:
        self._inner, self._ended, self._stop = inner, ended, stop

    async def __aiter__(self) -> AsyncIterator[bytes]:
        keep = max(len(value.encode()) for value in self._ended) * _WIDEST
        held = b""
        async for piece in self._inner:
            held += piece
            name = await find([held], self._ended)
            if name is not None:
                self._stop(name)
            if len(held) > keep:
                yield held[:-keep]
                held = held[-keep:]
        if held:
            yield held

    async def aclose(self) -> None:
        await self._inner.aclose()


def carried(parts: Iterable[bytes], ended: Mapping[str, str]) -> str | None:
    """The name of the first of the *ended* keys (``{value: name}``) that is in *parts*."""
    if not ended:
        return None
    forms = [(form, name) for value, name in ended.items() for form in _forms(value)]
    for part in parts:
        for text in _readings(part):
            for form, name in forms:
                if form in text:
                    return name
    return None


def _readings(part: bytes) -> Iterator[bytes]:
    yield part
    if b"%" in part:
        yield unquote_to_bytes(part)
    if b"\\" in part:
        yield _ESCAPE.sub(lambda found: chr(int(found[1], 16)).encode("utf-8", "surrogatepass")
                          if found[1] else found[2], part)


def _forms(value: str) -> set[bytes]:
    """*value* itself, and the base64 text it is part of at each of the three offsets, without
    the characters its neighbours decide."""
    raw = value.encode()
    forms = {raw}
    for offset in range(3):
        text = base64.b64encode(b"\0" * offset + raw)
        inner = text[(0, 2, 3)[offset]:len(text) - (0, 3, 2)[(offset + len(raw)) % 3]]
        forms |= {inner, inner.translate(bytes.maketrans(b"+/", b"-_"))}
    return forms
