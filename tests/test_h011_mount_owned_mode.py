"""H011/H217: a write on a mount that decides owners and modes itself (a Windows drive under WSL)."""

from __future__ import annotations

import os
import stat

import pytest

from agents.core import file_checkpoint_history as history
from tests.platform_marks import posix_file_owner

pytestmark = posix_file_owner


def _refused(monkeypatch):
    def chmod(*_args, **_kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(history.os, "chmod", chmod)


def _replace(folder, data: bytes) -> None:
    parent = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        history._replace(parent, "a.txt", data, 0o644)
    finally:
        os.close(parent)


def test_where_the_mount_owns_the_new_file_the_write_goes_through(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_bytes(b"old")
    _refused(monkeypatch)
    ours = os.geteuid()
    monkeypatch.setattr(history.os, "geteuid", lambda: ours + 1)        # what the mount reports is not us
    _replace(tmp_path, b"new")
    assert (tmp_path / "a.txt").read_bytes() == b"new" and sorted(p.name for p in tmp_path.iterdir()) == ["a.txt"]


def test_a_mode_refused_on_our_own_file_still_stops_the_write(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_bytes(b"old")
    (tmp_path / "a.txt").chmod(0o600)
    _refused(monkeypatch)
    with pytest.raises(PermissionError):
        _replace(tmp_path, b"new")
    assert (tmp_path / "a.txt").read_bytes() == b"old" and sorted(p.name for p in tmp_path.iterdir()) == ["a.txt"]
    assert stat.S_IMODE((tmp_path / "a.txt").stat().st_mode) == 0o600
