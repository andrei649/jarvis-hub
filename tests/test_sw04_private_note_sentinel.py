"""The search behind the private-note trial (SW-04) finds a marker wherever a hub could have put it.

The trial itself needs a browser: ``frontend/e2e/private-vault.spec.ts`` connects a vault, asks about
its private note and expects ``find`` to name no place. These tests hold that empty answer to account.
"""

import base64
import gzip
import io
import json
import sqlite3
import tarfile
import zipfile
import zlib

import pytest

from tests.support.marker_search import LENGTH, find, new_marker, unreadable

MARKER = new_marker()


def database(folder, value, *, wal=False, deleted=False):
    path = folder / "store.db"
    with sqlite3.connect(path) as db:
        if wal:
            db.execute("PRAGMA journal_mode=WAL")
        db.execute('CREATE TABLE "a ""table" (id INTEGER, body)')
        db.execute('INSERT INTO "a ""table" VALUES (1, ?)', (value,))
        if deleted:
            db.commit()
            db.execute("PRAGMA secure_delete=OFF")
            db.execute('DELETE FROM "a ""table"')
    db.close()
    return path


def tar_of(name, data):
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        member = tarfile.TarInfo(name)
        member.size = len(data)
        archive.addfile(member, io.BytesIO(data))
    return packed.getvalue()


def zip_of(name, data):
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, data)
    return packed.getvalue()


TEXT = f"a note about {MARKER}, private".encode()
FORMS = {
    "plain": TEXT,
    "capitals": TEXT.upper(),
    "utf-16": TEXT.decode().encode("utf-16"),
    "hexadecimal": TEXT.hex().encode(),
    "json": json.dumps({"ă": [f"\n{MARKER}\t"]}).encode(),
    "cut": f"a note about {MARKER[:LENGTH // 2 + 1]}…".encode(),
    "gzip": gzip.compress(TEXT),
    "zlib": zlib.compress(TEXT),
    "zip": zip_of("notes/one.md", TEXT),
    "archive in an archive": tar_of("inner.zip", zip_of("one.md", TEXT)),
    **{f"base64 at {before}": base64.b64encode(b"x" * before + TEXT) for before in range(3)},
}


@pytest.mark.parametrize("form", FORMS)
def test_a_marker_is_found_in_every_form_a_file_can_hold_it(tmp_path, form):
    (tmp_path / "other.txt").write_text("nothing of it", encoding="utf-8")
    (tmp_path / "leak.bin").write_bytes(FORMS[form])
    assert find(MARKER, tmp_path)
    assert all("leak.bin" in place for place in find(MARKER, tmp_path))
    assert find(new_marker(), tmp_path) == []


@pytest.mark.parametrize("value", [TEXT.decode(), "x" * 4000 + TEXT.decode() * 90, gzip.compress(TEXT)],
                         ids=["short", "over several pages", "packed"])
@pytest.mark.parametrize("wal", [False, True])
def test_a_marker_in_a_database_is_found_and_its_column_named(tmp_path, value, wal):
    database(tmp_path, value, wal=wal)
    assert any('store.db: a "table.body' in place for place in find(MARKER, tmp_path))


def test_a_deleted_row_that_is_still_in_the_pages_is_found(tmp_path):
    database(tmp_path, TEXT.decode(), deleted=True)
    assert find(MARKER, tmp_path) == [f"{tmp_path.name}/store.db"]


def test_an_archive_with_a_database_names_the_whole_way_to_the_marker(tmp_path):
    archive = tmp_path / "backup.tar.gz"
    archive.write_bytes(tar_of("data/store.db", database(tmp_path, TEXT.decode()).read_bytes()))
    assert 'backup.tar.gz: unpacked: data/store.db: a "table.body' in find(MARKER, archive)


def test_a_search_in_nothing_is_an_error_and_a_sealed_file_is_named(tmp_path):
    with pytest.raises(ValueError, match="nothing to search"):
        find(MARKER, tmp_path)
    (tmp_path / "empty.log").touch()
    with pytest.raises(ValueError, match="nothing to search"):
        find(MARKER, tmp_path / "empty.log")
    with pytest.raises(ValueError, match="nothing to search"):
        find(MARKER, tmp_path / "missing.log")
    with pytest.raises(ValueError, match="not a marker"):
        find("two", tmp_path)
    (tmp_path / "secrets.enc").write_bytes(b"sealed")
    assert unreadable(tmp_path) == [f"{tmp_path.name}/secrets.enc"]
    (tmp_path / "vault").mkdir()
    (tmp_path / "vault" / "note.md").write_bytes(TEXT)
    assert find(MARKER, tmp_path, leave_out=[tmp_path / "vault"]) == []
