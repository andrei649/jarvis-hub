"""Check or rebuild one stopped profile's derived chat search database offline."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from itertools import zip_longest
from pathlib import Path

from agents.core import backup, install_identity
from agents.core.memory import earlier_turns
from agents.core.memory import session_index as index
from agents.core.memory.private_db import ensure_private
from agents.core.session_files import is_session_stem
from scripts.nerva_import import _plain_kind, _preview_root


def _stamp(path: Path):
    kind = _plain_kind(path)
    if kind == "missing":
        return None
    if kind != "file":
        raise ValueError("plain files only")
    st = path.stat()
    if st.st_nlink != 1:
        raise ValueError("shared file")
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _inputs(root: Path):
    return {p: _stamp(p) for p in root.iterdir()
            if is_session_stem(p.name.removesuffix(earlier_turns.SUFFIX if p.name.endswith(earlier_turns.SUFFIX)
                                                   else ".json"))}


def _sidecars(db: Path) -> bool:
    return any(_stamp(db.with_name(db.name + suffix)) is not None for suffix in index._SIDECARS)


def _verify(conn):
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise sqlite3.DatabaseError("integrity check failed")
    # SQLite's ordinary integrity check does not validate the FTS posting lists.
    conn.execute("INSERT INTO turn_fts(turn_fts) VALUES('integrity-check')")


def _compare(db: Path, fresh, scratch: Path) -> str:
    # FTS verification takes a write transaction. Run it on a private copy.
    copy = scratch / "check.db"
    ensure_private(copy)
    shutil.copyfile(db, copy)
    try:
        with closing(sqlite3.connect(copy, isolation_level=None)) as current:
            if not index._current(index._versions(current)):
                return "stale"
            _verify(current)
            # Ignore allocation order. An absent FTS row must differ even when
            # the saved snapshot digest and every modification time still match.
            fresh.row_factory = None
            for sql in (
                "SELECT stem,mtime_ns,size,session_id,nturns,digest FROM sessions WHERE indexed=1 ORDER BY stem",
                "SELECT t.stem,t.session_id,t.turn_idx,t.role,t.content,t.ts,t.agent_id,t.media,f.seg "
                "FROM turns t LEFT JOIN turn_fts f ON f.rowid=t.id ORDER BY t.stem,t.turn_idx",
                "SELECT count(*) FROM turn_fts",
            ):
                if any(a != b for a, b in zip_longest(current.execute(sql), fresh.execute(sql))):
                    return "stale"
    except sqlite3.DatabaseError:
        return "damaged"
    return "current"


def _offline(root: Path, rebuild: bool) -> dict:
    db = index.index_path(root)
    previous = _stamp(db)
    if _sidecars(db):
        return {"state": "sidecars"}
    if previous is None and not rebuild:
        return {"state": "missing"}
    inputs = _inputs(root)
    with tempfile.TemporaryDirectory(prefix=".chat-index-", dir=root) as tmp:
        staged = Path(tmp) / index.INDEX_NAME
        with closing(index._connect_once(staged, index.OPEN_TIMEOUT)) as fresh:
            fresh.execute("BEGIN IMMEDIATE")
            for path in (path for path in inputs if path.suffix == ".json"):
                index._index_file(fresh, path.stem, path)
            index._commit(fresh)
            _verify(fresh)
            skipped = fresh.execute(
                "SELECT count(*) FROM sessions WHERE indexed=0 AND digest<>?",
                (index.NON_SESSION_DIGEST,),
            ).fetchone()[0]
            if skipped:
                return {"state": "incomplete", "skipped": skipped}
            turns = fresh.execute("SELECT count(*) FROM turns").fetchone()[0]
            state = "current" if rebuild else _compare(db, fresh, Path(tmp))
        if (backup.runtime_running_elsewhere(root) or _inputs(root) != inputs
                or _stamp(db) != previous or _sidecars(db) or _sidecars(staged)):
            return {"state": "changed"}
        if rebuild:
            os.replace(staged, db)
        return {"state": state, "expected_turns": turns}


def run(profile: Path, *, rebuild: bool) -> dict:
    root = _preview_root(profile)
    _stamp(root / install_identity.HUB_LOCK_FILE)
    _stamp(root / "runtime.pid")
    if install_identity.holds_hub_lock() or backup.runtime_running_elsewhere(root):
        return {"state": "active"}
    try:
        install_identity.acquire_hub_lock(root)
    except install_identity.HubAlreadyRunning:
        return {"state": "active"}
    try:
        if backup.runtime_running_elsewhere(root):
            return {"state": "active"}
        return _offline(root, rebuild)
    finally:
        install_identity.release_hub_lock()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "rebuild"))
    parser.add_argument("profile", type=Path, help="Absolute path to the stopped profile data root")
    args = parser.parse_args(argv)
    try:
        result = run(args.profile, rebuild=args.action == "rebuild")
    except (OSError, ValueError, sqlite3.Error, index.IndexUnavailable):
        result = {"state": "unavailable"}
    print(json.dumps(result))
    return 0 if result["state"] == "current" else 1


if __name__ == "__main__":
    raise SystemExit(main())
