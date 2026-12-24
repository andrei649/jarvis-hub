"""H693: what the search indexes of one profile are good for now, read without changing them.

Two stores keep a word index beside the text it was made from: the saved chats
(``session_index``) and the facts (``memory.db``). The text is the record; an index only makes a
search fast, and Nerva fills it again from the text. So a lost or unreadable one costs no
message and no fact, but a search that trusted it would miss some without a word. Each search
therefore compares the two first (:func:`session_index.lost_rows`, ``MemoryStore``) and reads the
text itself when they differ; this module answers the same question for ``nerva doctor``.

States: ``current``, ``stale`` (entries are missing or left over), ``damaged`` (SQLite cannot read
it), ``missing`` (nothing was indexed yet), ``busy`` (another program holds it).
"""

from __future__ import annotations

import contextlib
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote

from . import cjk_fts, session_index

CURRENT, STALE, DAMAGED, MISSING, BUSY = "current", "stale", "damaged", "missing", "busy"


@contextlib.contextmanager
def _reading(path: Path) -> Iterator[sqlite3.Connection]:
    """A connection that writes nothing beside *path*: a read-only open of a store that keeps a
    write-ahead log would otherwise make its two side files."""
    log, shared = (path.with_name(path.name + suffix) for suffix in ("-wal", "-shm"))
    pending = log.exists() and log.stat().st_size > 0
    with contextlib.ExitStack() as cleanup:
        source, mode = path, "mode=ro"
        if pending and not shared.exists():      # a hub that stopped badly: read a private copy with its log
            folder = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix=".index-", dir=path.parent)))
            source = folder / path.name
            for name in (path, log):
                shutil.copyfile(name, folder / name.name)
        elif not shared.exists():
            mode = "mode=ro&immutable=1"
        conn = sqlite3.connect(f"file:{quote(str(source))}?{mode}", uri=True, timeout=1.0)
        cleanup.callback(conn.close)
        yield conn


def _state(path: Path, judge) -> str:
    if not path.is_file():
        return MISSING
    try:
        with _reading(path) as conn:
            return judge(conn)
    except sqlite3.Error as exc:
        return BUSY if session_index.is_busy_error(exc) else DAMAGED
    except OSError:
        return BUSY


def _chats(conn: sqlite3.Connection) -> str:
    if not session_index.is_current(conn):
        return STALE
    conn.execute("SELECT count(*) FROM turn_fts WHERE turn_fts MATCH 'x'").fetchone()
    return STALE if session_index.lost_rows(conn) else CURRENT


def _facts(conn: sqlite3.Connection) -> str:
    known = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "memory" not in known:
        return MISSING
    if not {"memory_fts", "memory_fts_docsize", "memory_fts_meta"} <= known:
        return STALE
    version = conn.execute("SELECT value FROM memory_fts_meta WHERE name='segmenter'").fetchone()
    if version is None or version[0] != cjk_fts.SEGMENTER_VERSION:
        return STALE
    conn.execute("SELECT count(*) FROM memory_fts WHERE memory_fts MATCH 'x'").fetchone()
    return CURRENT if cjk_fts.same_rows(conn, "memory", "memory_fts") else STALE


def report(root: Path, *, facts: Path | None = None) -> dict[str, str]:
    """``{"chats": state, "facts": state}`` for the profile whose data is in *root*; *facts* is the
    facts store when it is not the one this install uses."""
    from . import store

    return {"chats": _state(session_index.index_path(Path(root)), _chats),
            "facts": _state(Path(facts or store.DEFAULT_DB_PATH), _facts)}
