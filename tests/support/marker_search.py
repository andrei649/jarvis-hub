"""Where did this text go? A search for one marker in everything a hub wrote or sent.

``new_marker()`` makes a word that exists nowhere else, of small letters only: JSON, URLs and HTML
write such a word as it is, so it needs no search for escapes. ``find(marker, folder, file, ...)``
names every place that has it, or either half of it (a preview that was cut), in any letter case:

* as text, in UTF-8 or UTF-16, in hexadecimal and in base64 at each of its three alignments;
* inside gzip, zlib, zip and tar files, and in the values of SQLite databases, whose text may lie in
  pieces in the file itself. The pages of a database are searched too: deleted text stays in them.

A place that does not exist, or that has nothing in it, is an error: a search in nothing proves
nothing. Encrypted files cannot be read, and are named by ``unreadable``.
"""

from __future__ import annotations

import base64
import gzip
import io
import secrets
import sqlite3
import string
import tarfile
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from pathlib import Path

LENGTH = 28
_SQLITE = b"SQLite format 3\0"
_GZIP = b"\x1f\x8b"
_SEALED = (".enc", ".key")


def new_marker() -> str:
    return "".join(secrets.choice(string.ascii_lowercase) for _ in range(LENGTH))


def find(marker: str, *places: Path, leave_out: Iterable[Path] = ()) -> list[str]:
    """The files, and what is inside them, that have *marker*. ``leave_out``: folders not looked in."""
    texts, exact = _forms(marker)
    found = []
    for file, name in _files(places, tuple(leave_out)):
        for inside, data in _opened(file.read_bytes(), name):
            small = data.lower()
            if any(form in small for form in texts) or any(form in data for form in exact):
                found.append(inside)
    return sorted(set(found))


def unreadable(*places: Path, leave_out: Iterable[Path] = ()) -> list[str]:
    """The files that are encrypted or hold a key: ``find`` says nothing about what they contain."""
    return [name for file, name in _files(places, tuple(leave_out)) if file.name.endswith(_SEALED)]


def _files(places: tuple[Path, ...], leave_out: tuple[Path, ...]) -> Iterator[tuple[Path, str]]:
    for place in places:
        files = [place] if place.is_file() else sorted(
            path for path in place.rglob("*") if path.is_file() and not path.is_symlink()
            and not any(path.is_relative_to(folder) for folder in leave_out))
        if not any(path.stat().st_size for path in files):
            raise ValueError(f"nothing to search in {place}")
        for path in files:
            yield path, path.relative_to(place.parent).as_posix()


def _forms(marker: str) -> tuple[list[bytes], list[bytes]]:
    """What to look for in small letters, and exactly as it is (base64)."""
    if len(marker) < 16 or not set(marker) <= set(string.ascii_lowercase):
        raise ValueError("not a marker of this module")
    texts, exact = [], []
    for half in (marker[:len(marker) // 2], marker[len(marker) // 2:]):
        plain = half.encode("ascii")
        texts += [plain, half.encode("utf-16-le"), half.encode("utf-16-be"), plain.hex().encode("ascii")]
        for before in range(3):   # the first and the last character also hold bits of their neighbours
            coded = base64.b64encode(b"\0" * before + plain)
            exact.append(coded[(before * 8 + 5) // 6:(before + len(plain)) * 8 // 6])
    return texts, exact


def _opened(data: bytes, name: str) -> Iterator[tuple[str, bytes]]:
    """*data* itself, and all that is packed in it."""
    yield name, data
    if data.startswith(_GZIP):
        yield from _opened(gzip.decompress(data), f"{name}: unpacked")
    elif data.startswith(_SQLITE):
        for column, value in _values(data):
            yield from _opened(value, f"{name}: {column}")
    elif data[:1] == b"\x78" and (plain := _inflated(data)):
        yield from _opened(plain, f"{name}: unpacked")
    elif data.startswith(b"PK") and zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as packed:
            for member in packed.namelist():
                yield from _opened(packed.read(member), f"{name}: {member}")
    elif data[257:262] == b"ustar":
        with tarfile.open(fileobj=io.BytesIO(data)) as packed:
            for member in packed:
                if member.isfile():
                    yield from _opened(packed.extractfile(member).read(), f"{name}: {member.name}")


def _inflated(data: bytes) -> bytes | None:
    try:
        return zlib.decompress(data)
    except zlib.error:
        return None                        # text that starts with an x


def _values(data: bytes) -> Iterator[tuple[str, bytes]]:
    # A database in memory has no write-ahead log beside it; its header must not ask for one.
    database = sqlite3.connect(":memory:")
    try:
        database.deserialize(data[:18] + b"\1\1" + data[20:])
        database.text_factory = bytes
        tables = [row[0].decode("utf-8") for row in database.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            try:
                rows = database.execute('SELECT * FROM "{}"'.format(table.replace('"', '""')))   # nosec B608
            except sqlite3.OperationalError as exc:
                if "no such module" not in str(exc):
                    raise
                continue                   # an extension's table: its data are in ordinary tables of their own
            columns = [column[0] for column in rows.description]
            for row in rows:
                for column, value in zip(columns, row, strict=True):
                    if isinstance(value, bytes):
                        yield f"{table}.{column}", value
    finally:
        database.close()
