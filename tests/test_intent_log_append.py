"""The signed action log grows by one entry per decision, not by a rewrite of the whole file."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agents.core.persistence import json_store
from agents.core.security import anchor
from agents.core.security.anchor import IntentLog

REPO = Path(__file__).resolve().parent.parent


def _log(path):
    return IntentLog(path, secret_key="k")


def _bytes_written():
    """What this process handed to the system in write calls (Linux only; the size check covers the rest)."""
    counters = Path("/proc/self/io")
    return int(counters.read_text().split("wchar:")[1].split()[0]) if counters.exists() else 0


def _filled(path, count):
    """A log with *count* entries, written in one go the way an older Nerva left it."""
    log = _log(path)
    for number in range(1, count + 1):
        entry = {"v": 2, "seq": number, "ts": float(number), "actor": "kernel", "action": f"act {number}",
                 "why": "ș \n  { [", "cause": "", "metadata": {"rows": [{"a": 1}, {}]}, "prev_hash": log.head()}
        entry["entry_hash"] = hashlib.sha256(log._body(log.head(), entry).encode()).hexdigest()
        entry["signature"] = log._sign(entry["entry_hash"])
        log._entries.append(entry)
    log._save()
    return log


def test_one_record_writes_a_bounded_number_of_bytes_in_a_long_log(tmp_path, monkeypatch):
    path = tmp_path / "log.json"
    _filled(path, 20_000)
    before = path.stat()
    log = _log(path)
    monkeypatch.setattr(json_store, "atomic_write_json", lambda *args, **kwargs: pytest.fail("rewrote the log"))
    writes = _bytes_written()
    for number in range(3):
        log.record("kernel", "authorize:payment", "grant", metadata={"number": number})
    assert _bytes_written() - writes < 3 * 700
    after = path.stat()
    assert after.st_ino == before.st_ino and 0 < after.st_size - before.st_size < 3 * 700
    # An older Nerva reads the file as one JSON list, and this one verifies all of it.
    assert [entry["seq"] for entry in json.loads(path.read_bytes())] == list(range(1, 20_004))
    assert _log(path).verify() == {"ok": True, "bad_seq": None, "n": 20_003}


@pytest.mark.parametrize("earlier", [0, 1, 3])
def test_an_append_cut_at_any_byte_leaves_a_log_that_verifies_and_goes_on(tmp_path, earlier):
    path = tmp_path / "log.json"
    _filled(path, earlier)
    whole = path.read_bytes()
    _log(path).record("kernel", "authorize:payment", "grant: ș", metadata={"rows": [{"a": "}\n]"}]})
    appended = path.read_bytes()
    cut_from = len(whole) - 1                      # the closing bracket is where the entry goes
    assert appended[:cut_from] == whole[:cut_from]
    for size in range(cut_from, len(appended) + 1):
        # The disk may also have grown the file before the bytes arrived.
        for rest in (b"", b"\0" * 40):
            path.write_bytes(appended[:size] + rest)
            log = _log(path)
            state = log.verify()
            assert state["ok"] and state["n"] in (earlier, earlier + 1), size
            log.record("kernel", "after the crash", "grant")
            assert [entry["action"] for entry in json.loads(path.read_bytes())][-1] == "after the crash"
            assert _log(path).verify() == {"ok": True, "bad_seq": None, "n": state["n"] + 1}
    assert [name for name in os.listdir(tmp_path) if "damaged" in name] == []


def test_a_changed_removed_or_moved_entry_is_still_found_after_appends(tmp_path):
    path = tmp_path / "log.json"
    log = _filled(path, 3)
    for number in range(3):
        log.record("kernel", f"late {number}", "grant")
    entries = json.loads(path.read_bytes())
    for change, bad in ((lambda rows: rows[4].update(why="deny"), 5),
                        (lambda rows: rows.pop(2), 4),
                        (lambda rows: rows.insert(1, rows.pop(4)), 5)):
        rows = json.loads(json.dumps(entries))
        change(rows)
        path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
        assert _log(path).verify()["bad_seq"] == bad
        _log(path).record("kernel", "one more", "grant")       # a new entry does not hide it
        assert _log(path).verify()["bad_seq"] == bad


def test_damage_inside_the_log_keeps_every_readable_entry_and_the_damaged_file(tmp_path, caplog):
    path = tmp_path / "log.json"
    log = _filled(path, 2)
    log.record("kernel", "third", "grant")
    log.record("kernel", "fourth", "grant")
    damaged = path.read_bytes().replace(b'"action": "third"', b'"action": "th\xffrd')
    path.write_bytes(damaged)
    with caplog.at_level("ERROR"):
        log = _log(path)
    assert "is damaged: 3 entries can be read" in caplog.text
    assert [entry["seq"] for entry in log.list()] == [4, 2, 1]
    assert log.verify() == {"ok": False, "bad_seq": 4, "reason": "hash", "n": 3}
    log.record("kernel", "fifth", "grant")
    kept = [name for name in os.listdir(tmp_path) if "damaged" in name]
    assert len(kept) == 1 and (tmp_path / kept[0]).read_bytes() == damaged
    assert [entry["action"] for entry in json.loads(path.read_bytes())] == ["act 1", "act 2", "fourth", "fifth"]
    assert _log(path).verify()["bad_seq"] == 4


@pytest.mark.parametrize("content", [b"", b"{}", b"no log at all", b'{"entries": ["x"]}'])
def test_a_file_that_is_no_log_is_kept_and_not_called_verified(tmp_path, content):
    path = tmp_path / "log.json"
    path.write_bytes(content)
    log = _log(path)
    assert log.verify() == {"ok": False, "bad_seq": None, "reason": "unreadable", "n": 0}
    log.record("kernel", "first", "grant")
    assert [(tmp_path / name).read_bytes() for name in os.listdir(tmp_path) if "damaged" in name] == [content]
    assert _log(path).verify() == {"ok": True, "bad_seq": None, "n": 1}


def test_a_failed_write_is_reported_and_its_entry_is_in_the_next_one(tmp_path, monkeypatch):
    path = tmp_path / "log.json"
    log = _filled(path, 2)
    real = Path.open

    def full_disk(self, *args, **kwargs):
        handle = real(self, *args, **kwargs)
        if self == path and "r+b" in args:
            handle.seek(log._end)
            handle.write(b",\n  {\"half\": ")
            handle.close()
            raise OSError(28, "No space left on device")
        return handle

    monkeypatch.setattr(Path, "open", full_disk)
    with pytest.raises(OSError, match="No space left"):
        log.record("kernel", "third", "grant")
    monkeypatch.undo()
    assert [entry["action"] for entry in log.list(1)] == ["third"]
    assert _log(path).verify() == {"ok": True, "bad_seq": None, "n": 2}
    log.record("kernel", "fourth", "grant")
    assert [entry["action"] for entry in _log(path).list()] == ["fourth", "third", "act 2", "act 1"]
    assert _log(path).verify()["ok"]


def test_two_processes_that_write_at_once_keep_one_chain_with_every_entry(tmp_path):
    path = tmp_path / "log.json"
    _filled(path, 2)
    code = ("import sys; from agents.core.security.anchor import IntentLog\n"
            "log = IntentLog(sys.argv[1], secret_key='k'); print('ready', flush=True); sys.stdin.readline()\n"
            "for number in range(40): log.record(sys.argv[2], f'{sys.argv[2]} {number}', 'grant')")
    writers = [subprocess.Popen([sys.executable, "-c", code, str(path), name], cwd=REPO, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE) for name in ("hub", "chat")]
    for writer in writers:
        assert writer.stdout.readline() == "ready\n"
    for writer in writers:
        writer.stdin.write("go\n")
        writer.stdin.flush()
    assert [writer.wait(60) for writer in writers] == [0, 0]
    for writer in writers:
        writer.stdin.close()
        writer.stdout.close()
    log = _log(path)
    assert log.verify() == {"ok": True, "bad_seq": None, "n": 82}
    for name in ("hub", "chat"):
        assert [entry["action"] for entry in reversed(log.list()) if entry["actor"] == name] == [
            f"{name} {number}" for number in range(40)]


def test_a_log_that_was_deleted_shortened_or_replaced_while_running_is_written_back(tmp_path):
    path = tmp_path / "log.json"
    log = _filled(path, 3)
    shorter = json.dumps(json.loads(path.read_bytes())[:2], indent=2)
    other = _filled(tmp_path / "other.json", 1)
    other.record("kernel", "another chain", "grant")
    other.record("kernel", "another chain", "grant")
    other.record("kernel", "another chain", "grant")
    for number, content in enumerate((None, shorter, (tmp_path / "other.json").read_text(encoding="utf-8")), 4):
        path.unlink()
        if content is not None:
            path.write_text(content, encoding="utf-8")
        log.record("kernel", f"act {number}", "grant")
        assert _log(path).verify() == {"ok": True, "bad_seq": None, "n": number}
        assert [entry["action"] for entry in _log(path).list()][-1] == "act 1"


@pytest.mark.skipif(os.name == "nt", reason="POSIX access bits and links")
def test_a_file_others_can_read_or_a_link_is_replaced_by_a_private_file_once(tmp_path):
    path = tmp_path / "log.json"
    _filled(path, 2)
    path.chmod(0o644)
    log = _log(path)
    log.record("kernel", "third", "grant")
    private = path.stat()
    assert private.st_mode & 0o777 == 0o600
    log.record("kernel", "fourth", "grant")
    assert path.stat().st_ino == private.st_ino              # from here on it grows in place
    target = tmp_path / "elsewhere.json"
    path.rename(target)
    path.symlink_to(target)
    seen = target.read_bytes()
    log.record("kernel", "fifth", "grant")
    assert not path.is_symlink() and target.read_bytes() == seen
    assert _log(path).verify() == {"ok": True, "bad_seq": None, "n": 5}


def test_a_disk_without_file_locks_still_gets_its_entries(tmp_path, monkeypatch):
    def refused(path):
        raise anchor.StoreLockError()

    path = tmp_path / "log.json"
    log = _filled(path, 1)
    monkeypatch.setattr(anchor, "locked_store", refused)
    log.record("kernel", "second", "grant")
    assert _log(path).verify() == {"ok": True, "bad_seq": None, "n": 2}
