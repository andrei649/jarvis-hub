"""npm_fetch.py — an approved npm install without npm (H055).

Nerva downloads the exact archives of :mod:`.npm_locks` from the one registry itself, compares each
with its SHA-512 before anything of it is unpacked, and puts them where npm would. No installer and no
script of a package runs, so nothing here needs a sandbox and it is the same on Linux, macOS and Windows.
A server is complete or absent: the packages are gathered beside the final folder and moved in at the end.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from .npm_locks import LOCKS
from .registry import REGISTRIES, ServerSpec

MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_UNPACKED_BYTES = 256 * 1024 * 1024
MAX_FILES = 20_000


class FetchFailed(RuntimeError):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def rows(row: ServerSpec) -> tuple[tuple[str, str, str], ...]:
    return LOCKS[row.recipe.packages[0]]


def described(row: ServerSpec) -> list[str]:
    """What the card shows and the approval is bound to: each archive with its hash."""
    return [f"{path.rpartition('node_modules/')[2]}@{version} {integrity}" for path, version, integrity in rows(row)]


def folder(base: Path, row: ServerSpec) -> Path:
    """Named after the package, so servers of one package (json, css, html) share it."""
    return base / "node" / row.recipe.packages[0].rpartition("@")[0]


def _url(path: str, version: str) -> str:
    name = path.rpartition("node_modules/")[2]
    return f"{REGISTRIES['npm']}{name}/-/{name.rpartition('/')[2]}-{version}.tgz"


def _refuse_unless_allowed() -> None:
    from agents.core.security import child_network

    if child_network.must_hold("lsp"):                 # the owner's network lists, as for an installer
        host = urlsplit(REGISTRIES["npm"]).hostname or ""
        reason = child_network.destination_refusal(host)
        if reason is not None:
            raise FetchFailed("network_refused", child_network.refusal_message(host, reason))


def _download(url: str, integrity: str, target: Path, deadline: float) -> int:
    from agents.core import outbound

    digest, size = hashlib.sha512(), 0
    try:
        with outbound.download(url, "download:language-server") as body, target.open("wb") as file:
            for piece in body:
                size += len(piece)
                if size > MAX_ARCHIVE_BYTES:
                    raise FetchFailed("archive_too_large", url)
                if time.monotonic() > deadline:
                    raise FetchFailed("timed_out", url)
                digest.update(piece)
                file.write(piece)
    except FetchFailed:
        raise
    except Exception as exc:  # noqa: BLE001 — httpx's and the way out's own errors, by their name
        raise FetchFailed("download_failed", f"{url}: {type(exc).__name__}") from exc
    if "sha512-" + base64.b64encode(digest.digest()).decode("ascii") != integrity:
        raise FetchFailed("archive_changed", f"{url} is not the file Nerva was tested with")
    return size


def _unpack(archive: Path, scratch: Path, target: Path) -> None:
    from agents.core import archive_safe

    shutil.rmtree(scratch, ignore_errors=True)
    try:
        archive_safe.extract_tar_path(archive, scratch, limits=archive_safe.ArchiveLimits(
            max_members=MAX_FILES, max_bytes=MAX_UNPACKED_BYTES))
    except archive_safe.ArchiveRejected as exc:
        raise FetchFailed("archive_refused", str(exc)) from exc
    inside = list(scratch.iterdir())
    if len(inside) != 1 or not inside[0].is_dir():
        raise FetchFailed("archive_refused", "not one folder")
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(inside[0], target)


def entry_point(modules: Path, name: str, package: str) -> Path:
    """The script of *package* that its ``bin`` calls *name*, inside the package."""
    home = modules / package
    bins = json.loads((home / "package.json").read_text(encoding="utf-8")).get("bin")
    raw = bins.get(name) if isinstance(bins, dict) else None
    parts = PurePosixPath(str(raw)).parts if raw else ()
    entry = home.joinpath(*parts)
    if not parts or ".." in parts or PurePosixPath(str(raw)).is_absolute() or not entry.is_file():
        raise FetchFailed("program_missing", name)
    return entry


def _link(modules: Path, name: str, entry: Path) -> None:
    folder = modules / ".bin"
    folder.mkdir(exist_ok=True)
    if os.name == "nt":
        relative = str(entry.relative_to(modules))
        (folder / f"{name}.cmd").write_text(f'@node "%~dp0..\\{relative}" %*\r\n', encoding="utf-8", newline="")
        return
    entry.chmod(0o755)
    (folder / name).symlink_to(os.path.relpath(entry, folder))


def install(row: ServerSpec, base: Path, *, seconds: float) -> str:
    """Fetch, check and place every archive of *row*'s package. Blocking; raises :class:`FetchFailed`."""
    from .registry import SERVERS

    _refuse_unless_allowed()
    deadline = time.monotonic() + seconds
    final = folder(base, row)
    new = final.with_name(f".{final.name}.new")
    old = final.with_name(f".{final.name}.old")
    work = final.with_name(f".{final.name}.work")
    final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    size = 0
    try:
        for leftover in (new, old, work):
            shutil.rmtree(leftover, ignore_errors=True)
        new.mkdir()
        work.mkdir()
        for path, version, integrity in rows(row):
            archive = work / "archive.tgz"
            size += _download(_url(path, version), integrity, archive, deadline)
            _unpack(archive, work / "unpacked", new.joinpath(*PurePosixPath(path).parts))
        package = row.recipe.packages[0].rpartition("@")[0]
        for other in SERVERS:
            if other.recipe.packages == row.recipe.packages:
                name = other.binaries[0]
                _link(new / "node_modules", name, entry_point(new / "node_modules", name, package))
        if final.exists():
            os.replace(final, old)
        try:
            os.replace(new, final)
        except OSError:
            if old.exists():
                os.replace(old, final)
            raise
    finally:
        for leftover in (new, old, work):
            shutil.rmtree(leftover, ignore_errors=True)
    return f"{len(rows(row))} packages, {size} bytes, each as pinned"


__all__ = ["FetchFailed", "described", "entry_point", "folder", "install", "rows"]
