"""store_seal.py: a store that must keep a text exactly keeps its credentials encrypted (H495).

Some of what the hub stores cannot be masked. A queued command runs with the arguments the owner
approved, a scheduled job with the prompt it was given, and a note is the owner's own. Such a
store puts each credential in the text through :func:`seal_text` before it writes and through
:func:`open_text` when it reads, so the running hub sees the text as it was and the file does not
hold the credential::

    curl -H 'x-api-key: [sealed:<key mark>:<ciphertext>]' https://api.example.test

What counts as a credential is ``store_scrub.scrub_stored_text``'s answer, and only the matched
part is encrypted: the rest stays readable, and JSON stays JSON. The key is the hub's own at-rest
key (``security/secrets.enc.key`` in the data folder, or ``JARVIS_SECRET_KEY``). Without it a
sealed part stays sealed (:func:`unopened`): it is never shown as if it were the text, and what
holds one does not run. A text that needs sealing and cannot be sealed is not written. One that
cannot be checked is encrypted whole, except in a database: there it is not written, because a status
or a date would be sealed with it, and no query would find that row again.

:class:`SealedConnection` does this for every text a SQLite store writes or reads, and
:func:`seal_earlier` for what the file already held.

This is for a store. A screen, a card, a log and an export mask: ``store_scrub`` and
``log_redaction.scrub_record``, for which a sealed part is a credential like any other.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import sqlite3
import threading
import time
import zlib
from collections.abc import Callable, Iterable, Mapping
from itertools import chain, islice
from pathlib import Path
from typing import Any

from .log_redaction import scrub_record
from .store_scrub import (
    MASK,
    SEALED,
    Place,
    can_check,
    find_credentials,
    holds_credential,
    pair_up,
    replace_places,
    scrub_stored_text,
)

logger = logging.getLogger("jarvis.security.store_seal")

_lock = threading.Lock()
_ciphers: dict[str, Any] = {}            # a key's mark: the cipher
_marks: dict[tuple[str, str], str] = {}  # where the key is: its mark


class SealUnavailable(OSError):
    """The text holds a credential that could not be encrypted, so it was not stored."""


class MaskedEdit(ValueError):
    """An edit holds a mask in a place where there was no credential to keep."""

    def __init__(self) -> None:
        super().__init__("the edit has [REDACTED:...] where there was no credential; write the credential itself "
                         "there, or leave that text as it was")


def _own_mark(*, make: bool = True) -> str:
    """The mark of this data folder's key, which is made when it is first needed for writing."""
    from ..env_config import env_str
    from ..paths import data_path

    return _mark_of(data_path("security", "secrets.enc"), env_str("JARVIS_SECRET_KEY"), make=make)


def _mark_of(path: Path, given: str, *, make: bool) -> str:
    """The mark of the key beside *path*, or of the key or passphrase *given* in the environment."""
    from ..secrets import SecretStore, _looks_like_fernet_key

    where = (str(path), hashlib.sha256(given.encode()).hexdigest())
    with _lock:
        if where not in _marks:
            if not (make or _looks_like_fernet_key(given)
                    or path.with_name(path.name + (".salt" if given else ".key")).is_file()):
                raise LookupError("there is no key here")
            cipher = SecretStore(path, key=given)
            mark = hashlib.sha256(b"nerva-store-seal\0" + bytes(cipher._key_b64)).hexdigest()[:16]
            _ciphers[mark] = cipher
            _marks[where] = mark
        return _marks[where]


def seal_text(text: str) -> str:
    """*text* with every credential in it encrypted; the same text when it holds none. A JSON
    text stays JSON. The same text gives the same answer each time, so a database can compare
    two of them."""
    if not isinstance(text, str) or not text or scrub_stored_text(text) == text:
        return text
    try:
        try:
            places = find_credentials(text)
        except ValueError:                   # JSON too deep to be walked: all of it, as one value
            places = [Place(0, len(text), "", '"')]
        mark = _own_mark()
        cipher = _ciphers[mark]

        def put(secret: str, place: Place) -> str:
            kind = "sealed-json" if place.quote else "sealed"
            return f"{place.quote}[{kind}:{mark}:{cipher.encrypt_same(secret)}]{place.quote}"

        return replace_places(text, places, put)
    except Exception as exc:
        raise SealUnavailable(
            "this holds a credential, and the hub's at-rest key could not encrypt it, so it was not stored"
        ) from exc


def reader(root: Path, given: str = "") -> Callable[[bytes], str]:
    """What reads the texts of a database below *root*, another data folder or a copy of it, for
    ``text_factory``. *given*: its ``JARVIS_SECRET_KEY``. It makes no key and encrypts nothing."""
    def read(raw: bytes) -> str:
        if b"[sealed" in raw:
            with contextlib.suppress(LookupError, OSError):
                _mark_of(root / "security" / "secrets.enc", given, make=False)
        return _cell(raw)

    return read


def _opened(match: re.Match) -> str:
    mark, token = match.group("mark"), match.group("token")
    try:
        if mark not in _ciphers:
            _own_mark(make=False)
        opened = _ciphers[mark].decrypt_value(token)
        return opened if match.group("whole") else (match.group("quote") or "") + opened
    except Exception as exc:
        logger.warning("a sealed part of a stored text could not be opened (%s)", type(exc).__name__)
        return match.group()


#: Either form: a sealed part of a text, or a whole JSON value with the quotes it was given.
_STORED = re.compile(r'(?P<quote>\\*+")?\[sealed(?P<whole>-json)?:(?P<mark>[0-9a-f]{16}):(?P<token>[A-Za-z0-9_:=-]{16,})\]'
                     r'(?(whole)(?(quote)(?P=quote)))')


def open_text(text: str) -> str:
    """*text* as it was before :func:`seal_text`."""
    return _STORED.sub(_opened, text) if isinstance(text, str) and "[sealed" in text else text


_ANY_SEALED = r"\[sealed(?:-json)?:[0-9a-f]{16}:[A-Za-z0-9_:=-]{16,}\]"


def same_text(stored: str, asked: str) -> bool:
    """Whether *stored*, read back from a store, is *asked*. A part that could not be opened (its key
    is gone) counts as equal to whatever stands there: for a rule that forbids, never for one that allows."""
    if stored == asked or not SEALED.search(stored):
        return stored == asked
    return re.fullmatch(".+".join(re.escape(plain) for plain in re.split(_ANY_SEALED, stored)), asked, re.S) is not None


def unopened(value: Any) -> bool:
    """Whether *value*, read back from a store, still has a sealed part: the key is not here."""
    if isinstance(value, str):
        return SEALED.search(value) is not None
    if isinstance(value, Mapping):
        return any(unopened(key) or unopened(item) for key, item in value.items())
    return isinstance(value, (list, tuple)) and any(unopened(item) for item in value)


# ── whole files ──────────────────────────────────────────────────────────────

_FILE_HEAD = b"nerva-sealed-file:1:"
#: A larger file is encrypted without looking: that takes a moment, reading it takes seconds.
_LOOK_AT = 1024 * 1024


def seal_file(data: bytes, *, cap: int) -> bytes:
    """The bytes a store writes for its copy of a file: the file itself, or, when it holds a
    credential, the file encrypted whole. One that would be over *cap* bytes stays as it is."""
    if len(data) <= _LOOK_AT:
        text = data.decode("utf-8", "surrogateescape")
        if scrub_stored_text(text) == text and not data.startswith(_FILE_HEAD):
            return data
    try:
        sealed = _sealed_file(data)
    except Exception as exc:
        raise SealUnavailable("this file holds a credential, and the hub's at-rest key could not encrypt its "
                              "copy, so no copy was made") from exc
    if len(sealed) > cap:
        logger.warning("a copy of a file of %d bytes is too large to encrypt; it is kept as it is", len(data))
        return data
    return sealed


def _sealed_file(data: bytes) -> bytes:
    mark = _own_mark()
    return _FILE_HEAD + mark.encode() + b":" + _ciphers[mark].encrypt_bytes(zlib.compress(data, 1))


def seal_whole(data: bytes) -> bytes:
    """*data* encrypted whatever it holds, for what may not be on the disk in the clear at all."""
    try:
        return _sealed_file(data)
    except Exception as exc:
        raise SealUnavailable("the hub's at-rest key could not encrypt this, so it was not stored") from exc


def open_whole(stored: bytes) -> bytes | None:
    """What :func:`seal_whole` was given; None when it cannot be opened here."""
    opened = open_file(stored)
    return None if opened == stored else opened


def sealed_size(size: int) -> int:
    """The most bytes :func:`seal_file` makes of *size*."""
    return (size + size // 1000 + 1024) * 4 // 3 + 1024


def open_file(stored: bytes) -> bytes:
    """What :func:`seal_file` was given. Bytes that cannot be opened come back as they are, and
    fail the store's own digest check."""
    if not stored.startswith(_FILE_HEAD):
        return stored
    mark, _, token = stored[len(_FILE_HEAD):].partition(b":")
    try:
        if mark.decode("ascii") not in _ciphers:
            _own_mark()
        return zlib.decompress(_ciphers[mark.decode("ascii")].decrypt_bytes(token))
    except Exception as exc:
        logger.warning("the encrypted copy of a file could not be opened (%s)", type(exc).__name__)
        return stored


# ── SQLite ───────────────────────────────────────────────────────────────────

def _cell(raw: bytes) -> str:
    text = raw.decode("utf-8")
    return open_text(text) if b"[sealed" in raw else text


def _texts(parameters: Any) -> list[str]:
    values = parameters.values() if isinstance(parameters, Mapping) else parameters or ()
    return [value for value in values if isinstance(value, str) and len(value) >= 8]


#: A statement that stores nothing.
_READS = re.compile(r"\s*(?:SELECT|PRAGMA|EXPLAIN)\b", re.IGNORECASE)


def _sealed_parameters(parameters: Any, sql: str = "") -> Any:
    if not parameters:
        return parameters
    if not isinstance(parameters, Mapping):
        parameters = tuple(parameters)              # read twice below; it may be read only once
    if not holds_credential(_texts(parameters)):    # asked once for the whole row
        return parameters
    if not can_check():
        if _READS.match(sql):
            return parameters
        raise SealUnavailable("the credentials this hub holds could not be read, so this was not checked and not stored")
    values = parameters.values() if isinstance(parameters, Mapping) else parameters
    sealed = [seal_text(value) if isinstance(value, str) and len(value) >= 8 else value for value in values]
    return dict(zip(parameters, sealed, strict=True)) if isinstance(parameters, Mapping) else tuple(sealed)


def _sealed_rows(rows: Iterable) -> Iterable:
    """:func:`_sealed_parameters` of each row, asked once for :data:`_TOGETHER` of them."""
    rows = iter(rows)
    while batch := [row if isinstance(row, Mapping) else tuple(row) for row in islice(rows, _TOGETHER)]:
        yield from (map(_sealed_parameters, batch) if holds_credential(chain.from_iterable(map(_texts, batch))) else batch)


class _SealedCursor(sqlite3.Cursor):
    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        return super().execute(sql, _sealed_parameters(parameters, sql))

    def executemany(self, sql: str, rows: Iterable, /) -> sqlite3.Cursor:
        return super().executemany(sql, _sealed_rows(rows))


class SealedConnection(sqlite3.Connection):
    """``sqlite3.connect(path, factory=SealedConnection)``: what a statement is given is sealed,
    what a query answers is opened. SQL itself sees the sealed text. ``=``, ``IS``, ``IN``, UNIQUE and
    ON CONFLICT still work on it, because the same text is sealed the same way each time. ``LIKE``,
    ``<`` and a comparison with a row that :func:`seal_earlier` has not reached do not; a rule that
    has to hold regardless compares the opened texts (:func:`same_text`)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.text_factory = _cell

    def cursor(self, factory: Any = _SealedCursor) -> sqlite3.Cursor:
        return super().cursor(factory)

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql: str, rows: Iterable, /) -> sqlite3.Cursor:
        return self.cursor().executemany(sql, rows)


#: How long one start of the hub looks at a file's earlier rows; the next start goes on from there.
EARLIER_SECONDS = 1.0
_TOGETHER = 200


def seal_earlier(conn: sqlite3.Connection, name: str) -> int:
    """Seal what the file *name* held before it was written through :class:`SealedConnection`;
    how many rows had something. Each table is read once, for :data:`EARLIER_SECONDS` per start.
    A sealed row reads back exactly as before, so nothing signed or compared changes.
    Triggers do not run for it: the text is the same (a page monitor would start over).
    ``secure_delete`` has SQLite write zeros over what it replaces. Best effort: a file that
    cannot be read or sealed now is tried again at the next start."""
    return change_earlier(conn, name, seal_text)


def change_earlier(conn: sqlite3.Connection, name: str, change: Callable[[str], str]) -> int:
    """:func:`seal_earlier` with another *change* of each text: a store that masks what it writes has
    its earlier rows masked, and there the triggers run, because the text is another one."""
    if not isinstance(conn, SealedConnection) or conn.in_transaction:
        return 0
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, change is not seal_text)
        try:
            found = _change_earlier(conn, change)
        finally:
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, True)
        conn.execute("COMMIT")
        if found:                            # and what the log beside the file holds of them
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except Exception as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        logger.warning("what %s held earlier was not %s (%s)", name, "encrypted" if change is seal_text else "masked",
                       type(exc).__name__)
        return 0
    if found:
        logger.info("%s what %d earlier rows of %s held", "encrypted" if change is seal_text else "masked", found, name)
    return found


def earlier_left(conn: sqlite3.Connection) -> bool:
    """Whether :func:`change_earlier` has rows of this file still to read."""
    try:
        reached = dict(map(tuple, conn.execute("SELECT name,reached FROM sealed_so_far").fetchall()))
        return any(reached.get(table, 0) >= 0 for table in _tables(conn))
    except sqlite3.Error:
        return False


def _tables(conn: sqlite3.Connection) -> list[str]:
    """The tables whose rows can be read and rewritten one by one."""
    return [name for name, sql in map(tuple, conn.execute(
        "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall())
        if name != "sealed_so_far" and "VIRTUAL TABLE" not in str(sql).upper()
        and "WITHOUT ROWID" not in str(sql).upper()]


def _changed(row: tuple, columns: list[str], change: Callable[[str], str]) -> dict[str, str]:
    return {column: new for column, value in zip(columns, row, strict=True)
            if isinstance(value, str) and (new := change(value)) != value}


def _rewrite(conn: sqlite3.Connection, name: str, rowid: int, changed: Mapping[str, str]) -> None:
    sets = ",".join('"' + column.replace('"', '""') + '"=?' for column in changed)
    conn.cursor(sqlite3.Cursor).execute(      # as it is: already sealed, or masked
        f"UPDATE {name} SET {sets} WHERE rowid=?", (*changed.values(), rowid))  # nosec B608


def mask_database(conn: sqlite3.Connection) -> int:
    """Mask every credential, sealed or not, in the texts of a copy of a store that is handed out;
    how many rows had one. *conn* is a plain connection to that copy."""
    found = 0
    conn.execute("PRAGMA secure_delete=ON")
    for table in _tables(conn):
        name = '"' + table.replace('"', '""') + '"'      # from the database's own catalogue
        columns = [column[1] for column in conn.execute(f"PRAGMA table_info({name})").fetchall()]
        for rowid, *row in conn.execute(f"SELECT rowid,* FROM {name}").fetchall():  # nosec B608
            if changed := _changed(tuple(row), columns, scrub_stored_text):
                found += 1
                _rewrite(conn, name, rowid, changed)
    conn.commit()
    return found


def _change_earlier(conn: SealedConnection, change: Callable[[str], str]) -> int:
    conn.execute("CREATE TABLE IF NOT EXISTS sealed_so_far (name TEXT PRIMARY KEY, reached INTEGER NOT NULL)")
    reached = {row[0]: row[1] for row in conn.execute("SELECT name,reached FROM sealed_so_far").fetchall()}
    found, until = 0, time.monotonic() + EARLIER_SECONDS
    for table in _tables(conn):
        at = reached.get(table, 0)
        if at < 0:                         # this table is done
            continue
        name = '"' + table.replace('"', '""') + '"'      # from the database's own catalogue
        while time.monotonic() < until:
            rows = conn.execute(f"SELECT rowid,* FROM {name} WHERE rowid>? ORDER BY rowid LIMIT ?",  # nosec B608
                                (at, _TOGETHER)).fetchall()
            if not rows:
                at = -1
                break
            at = rows[-1][0]
            texts = [value for row in rows for value in tuple(row)[1:] if isinstance(value, str)]
            if not holds_credential(texts):
                continue
            columns = [column[1] for column in conn.execute(f"PRAGMA table_info({name})").fetchall()]
            for row in map(tuple, rows):
                if changed := _changed(row[1:], columns, change):
                    found += 1
                    conn.execute("PRAGMA secure_delete=ON")
                    _rewrite(conn, name, row[0], changed)
        conn.execute("INSERT INTO sealed_so_far VALUES (?,?) ON CONFLICT(name) DO UPDATE SET reached=excluded.reached",
                     (table, at))
    return found


# ── an edit of what a screen masked ──────────────────────────────────────────


def restore_edit(original: Any, edited: Any) -> Any:
    """*edited*, the values a person changed on a screen that masked them, with each mask that is
    still in its place put back to what it stood for. A mask that stands for nothing there (moved
    to another field, or typed) raises :class:`MaskedEdit`: it must not be used as if it were the
    credential."""
    return _restore(original, scrub_record(original), edited)


def named_as_shown(name: str, names: Iterable[str]) -> str:
    """The one of *names* that a screen shows as *name*, which has a mask in it; *name* itself when
    there is none, or more than one. For a request that names a thing by its text."""
    if not isinstance(name, str) or not MASK.search(name):
        return name
    found = [real for real in names if isinstance(real, str) and scrub_stored_text(real) == name]
    return found[0] if len(found) == 1 else name


def _restore(original: Any, shown: Any, edited: Any) -> Any:
    if type(edited) is type(shown) and edited == shown:
        return original
    if isinstance(edited, dict):
        was: dict = {}
        if isinstance(original, Mapping) and isinstance(shown, Mapping) and len(shown) == len(original):
            was = {name: (key, original[key], shown[name]) for name, key in zip(shown, original, strict=True)}
        out = {}
        for name, item in edited.items():
            key, before, masked = was.get(name, (name, None, None))
            if key == name and isinstance(name, str) and MASK.search(name):
                raise MaskedEdit
            out[key] = _restore(before, masked, item)
        return out
    if isinstance(edited, (list, tuple)):
        rows = (list(zip(original, shown, strict=True)) if isinstance(original, (list, tuple)) and isinstance(shown, (list, tuple))
                else [])
        return [_restore(*(rows[at] if at < len(rows) else (None, None)), item) for at, item in enumerate(edited)]
    if not isinstance(edited, str) or not MASK.search(edited) or edited == original:
        return edited
    if isinstance(original, str) and isinstance(shown, str) and MASK.findall(edited) == MASK.findall(shown):
        parts = pair_up(original, shown)
        if parts is not None:
            return "".join(plain + secret for plain, (_was, secret) in zip(MASK.split(edited), parts, strict=True))
    raise MaskedEdit
