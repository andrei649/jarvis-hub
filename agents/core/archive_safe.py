"""archive_safe.py — the one place Nerva unpacks or produces an archive (H503).

Hermes keeps this logic in a single module on purpose: a second transfer surface
that grows its own extractor is exactly how a weaker one ships. Nerva had two — the
backup tar restore and the marketplace zip install — each correct against ``../``
and neither against the rest of the list. Both now call this module, and
``tests/test_archive_safe.py`` fails if any other product module opens an archive for
reading or calls an extract-family method.

Unpacking (``extract_tar`` / ``extract_tar_path`` / ``extract_zip`` / ``extract_zip_bytes``):

* **Names are normalised before they are trusted.** ``\\`` is folded to ``/`` first,
  so a Windows-authored member cannot smuggle a separator past a POSIX parse; then
  empty, POSIX-absolute, Windows-absolute, UNC, drive-lettered and any ``..`` part
  are refused (:func:`normalize_member`).
* **Directories and regular files only — anything else RAISES.** Symlinks, hardlinks,
  device nodes, fifos and sparse members are not skipped: a tampered archive fails the
  import instead of restoring a quietly incomplete tree that reports success.
* **Validated before a byte is written.** A pre-scan checks every member (name, type,
  conflicts, count, declared size) and what already exists in the destination, and reads
  the stream to its end (so a gzip CRC or a corrupt header is seen) — so a rejection
  leaves nothing behind. :attr:`ArchiveRejected.partial` says when a failure came after
  the first write instead (a read error mid-stream), so a caller never claims "nothing
  restored" when that is not true.
* **Existing content is replaced, never written through.** A path is never followed
  through a link that already exists in the destination: a link on the way to a member
  is refused; a link, a hardlinked name or a special file AT a file member's name is
  unlinked and the file created fresh (``O_EXCL | O_NOFOLLOW``). A directory where a file
  goes, or a file where a directory goes, is refused in the pre-scan.
* **Bomb caps.** A member-count cap and a total-uncompressed-bytes cap
  (:class:`ArchiveLimits`). The byte budget is also clamped to the destination's free
  space, crediting the bytes of the files the archive replaces (so an in-place restore
  of a large data root still fits). Declared sizes are checked up front and bytes are
  counted again while streaming. Tar header payloads (PAX records, GNU long names) are
  capped before tarfile reads them into memory (:class:`_GuardedTarInfo`).

Producing (``atomic_write`` / ``collect_regular_files``):

* ``tarfile.open(path, "w")`` truncates the destination the instant it opens, so a
  failed backup used to leave a truncated archive under a final name. Writes go to a
  sibling temp file, are fsynced, then ``os.replace``d into place.
* The export walk skips symlinks, so a link planted in the tree cannot pull an
  arbitrary file (a key, ``/etc/shadow``) into an archive that leaves the machine.

This module performs file I/O only where a caller points it; it holds no authority of
its own. Who may restore or install is decided by the callers (an admin-guarded
route, the moderation/signature gates, the operator CLI).
"""

from __future__ import annotations

import errno
import gzip
import hashlib
import io
import logging
import os
import re
import secrets
import shutil
import stat
import tarfile
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

logger = logging.getLogger("jarvis.archive_safe")

_CHUNK = 1024 * 1024
_DRIVE = re.compile(r"^[A-Za-z]:")
_MAX_NAME_IN_ERROR = 160

# Tar header payloads — PAX records and GNU long names/links — are read whole into memory
# by tarfile BEFORE a member exists to check. A real one is a few hundred bytes; these
# caps keep a tiny compressed archive from declaring gigabytes of "header".
_MAX_HEADER_PAYLOAD = 1024 * 1024
_MAX_HEADER_TOTAL = 256 * 1024 * 1024
# Zeros after the end-of-archive marker are record padding (10 KiB for tarfile and GNU
# tar's default); anything non-zero there, or more than this much, is not a clean end.
_MAX_TRAILING_PADDING = 64 * 1024 * 1024

# What a damaged stream raises from tarfile / gzip / zlib / zipfile while it is read.
_CORRUPT = (tarfile.TarError, EOFError, zlib.error, gzip.BadGzipFile, zipfile.BadZipFile)


class ArchiveRejected(ValueError):
    """The archive is unsafe, corrupt or over its limits; nothing from it may be trusted.

    A ``ValueError`` so every existing caller that maps ValueError to a refusal (the
    install-zip route → 400, the backup routes → a failed drill) keeps doing so.

    ``partial`` is False when the rejection came before the first write (the pre-scan),
    True when extraction had already changed the destination (a read error mid-stream,
    or the destination changing underneath it).
    """

    def __init__(self, message: str, *, partial: bool = False):
        super().__init__(message)
        self.partial = partial


@dataclass(frozen=True)
class ArchiveLimits:
    """Caps against archive bombs: how many members, how many uncompressed bytes."""

    max_members: int
    max_bytes: int


DEFAULT_LIMITS = ArchiveLimits(max_members=10_000, max_bytes=2 * 1024 ** 3)


def _show(name: object) -> str:
    text = repr(name)
    return text if len(text) <= _MAX_NAME_IN_ERROR else text[:_MAX_NAME_IN_ERROR] + "…'"


# ── names ──────────────────────────────────────────────────────────
def normalize_member(name: str, *, allow_root: bool = False) -> tuple[str, ...]:
    """Return the safe relative parts of an archive member name, or raise.

    ``\\`` is folded to ``/`` BEFORE anything else, so ``..\\evil`` is seen as the
    traversal it is on every platform. Refused: empty names, NUL, a leading ``/``
    (POSIX-absolute, and — after the fold — Windows root-relative and UNC), a drive
    prefix (``C:/x``, ``c:x``), an empty interior part and any ``..`` part. ``.`` parts
    are dropped (``./dir/a`` is ``dir/a``). With *allow_root* a name that reduces to
    nothing (a ``./`` directory entry) returns ``()`` — the destination itself.
    """
    if not isinstance(name, str) or not name:
        raise ArchiveRejected(f"empty member name: {_show(name)}")
    if "\x00" in name:
        raise ArchiveRejected(f"NUL in member name: {_show(name)}")
    folded = name.replace("\\", "/")
    if folded.startswith("/"):
        raise ArchiveRejected(f"absolute member name: {_show(name)}")
    if _DRIVE.match(folded):
        raise ArchiveRejected(f"drive-lettered member name: {_show(name)}")
    body = folded.rstrip("/")  # a trailing slash only marks a directory
    if not body:
        raise ArchiveRejected(f"empty member name: {_show(name)}")
    parts: list[str] = []
    for part in body.split("/"):
        if part == "":
            raise ArchiveRejected(f"empty path part in member name: {_show(name)}")
        if part == "..":
            raise ArchiveRejected(f"'..' in member name: {_show(name)}")
        if part == ".":
            continue
        parts.append(part)
    if not parts and not allow_root:
        raise ArchiveRejected(f"member name names the destination itself: {_show(name)}")
    return tuple(parts)


# ── the shared plan: validate everything before writing anything ──
@dataclass(frozen=True)
class _Entry:
    parts: tuple[str, ...]
    kind: str  # "dir" | "file"
    size: int
    ref: object  # the TarInfo / ZipInfo to stream from
    name: str


def _freed_by_unlink(st: os.stat_result) -> int:
    """Bytes the filesystem gets back when this (single-link) file is replaced."""
    blocks = getattr(st, "st_blocks", None)
    return int(blocks) * 512 if blocks is not None else int(st.st_size)


def _pathconf(dest: Path, name: str, default: int) -> int:
    try:
        value = os.pathconf(dest, name)
    except (OSError, ValueError, AttributeError):
        return default
    return value if isinstance(value, int) and value > 0 else default


class _Planner:
    """Accumulates validated entries; raises on the first unsafe one.

    *last_wins* names top-level file members that may appear twice: the second is the
    one written and the first is dropped unwritten (``superseded``). A third occurrence,
    and every other duplicate, is refused. Only a caller that owns the name — the backup
    manifest, which pre-fix backups of a restored root carry exactly twice — passes one.
    A dropped member still counts against both bomb caps: the member count and the
    declared bytes are what the archive *holds*, not what gets written.
    """

    def __init__(self, dest: Path, limits: ArchiveLimits,
                 last_wins: Collection[str] = (), exclude_top: Collection[str] = ()):
        self.root = dest
        self.limits = limits
        self.last_wins = frozenset((name,) for name in last_wins)
        self.superseded: list[tuple[str, ...]] = []
        # H162 review: top-level names a caller never lets an archive write (a backup's
        # own backups/ dir, the live credential dirs). Their members are validated by
        # name, counted against both bomb caps, and never written; ``excluded`` lists the
        # file members dropped so the caller can say so.
        self.exclude_top = frozenset(exclude_top)
        self.excluded: list[tuple[str, ...]] = []
        # What the destination's filesystem can name: a component or a whole path past
        # these fails at write time, after earlier members landed, so the pre-scan
        # refuses them while nothing has been written (ENAMETOOLONG deep in a new tree
        # is never seen by the existing-path walk below).
        self.name_max = _pathconf(dest, "PC_NAME_MAX", 255)
        self.path_max = _pathconf(dest, "PC_PATH_MAX", 4096)
        self.cap = int(limits.max_bytes)
        self.free = _free_space(dest)
        self.reclaimable = 0  # bytes of existing files that members will replace
        self.budget, self.budget_reason = self.cap, "the configured bytes cap"
        self.entries: list[_Entry] = []
        self.members = 0  # every member seen, a superseded one included
        self.declared = 0
        self._files: set[tuple[str, ...]] = set()
        self._dirs: set[tuple[str, ...]] = set()
        self._real_dirs: set[tuple[str, ...]] = set()  # verified directories already in dest

    def add(self, name: str, kind: str, size: int, ref: object) -> None:
        if self.members >= self.limits.max_members:
            raise ArchiveRejected(
                f"archive has more than {self.limits.max_members} members")
        self.members += 1
        parts = normalize_member(name, allow_root=(kind == "dir"))
        if parts and parts[0] in self.exclude_top:
            if kind == "file":
                self.declared += max(0, int(size))
                if self.declared > self.cap:
                    raise ArchiveRejected(
                        f"archive expands past {self.cap} bytes (the configured bytes cap)")
                self.excluded.append(parts)
            return
        if kind == "file" and parts in self.last_wins and parts in self._files:
            if parts in self.superseded:
                raise ArchiveRejected(f"duplicate file member: {_show(name)}")
            self._supersede(parts)
        else:
            self._check_length(parts, name)
            self._check_conflicts(parts, kind, name)
            if parts:
                self._check_existing(parts, kind, name)
                _contained(self.root, parts, kind, name)
        if kind == "file":
            self.declared += max(0, int(size))
            if self.declared > self.cap:
                raise ArchiveRejected(
                    f"archive expands past {self.cap} bytes (the configured bytes cap)")
        self.entries.append(_Entry(parts, kind, max(0, int(size)), ref, name))

    def _supersede(self, parts: tuple[str, ...]) -> None:
        """Drop the earlier file entry at *parts*; the member being added replaces it.

        Its declared bytes stay counted (see the class docstring), and this runs at most
        once per name, so the scan is bounded by one pass per owned name.
        """
        for index, entry in enumerate(self.entries):
            if entry.kind == "file" and entry.parts == parts:
                del self.entries[index]
                self.superseded.append(parts)
                return

    def _check_length(self, parts: tuple[str, ...], name: str) -> None:
        if any(len(os.fsencode(part)) > self.name_max for part in parts):
            raise ArchiveRejected(f"member name too long for the destination: {_show(name)}")
        if len(os.fsencode(str(self.root.joinpath(*parts)))) >= self.path_max:
            raise ArchiveRejected(f"member path too long for the destination: {_show(name)}")

    def finish(self) -> None:
        """Settle the byte budget once every member (and every file it replaces) is known."""
        if self.free is not None:
            room = self.free + self.reclaimable
            if room < self.budget:
                self.budget = room
                self.budget_reason = ("the free space on the destination, counting the "
                                      "files this archive replaces" if self.reclaimable
                                      else "the free space on the destination")
        if self.declared > self.budget:
            raise ArchiveRejected(
                f"archive expands past {self.budget} bytes ({self.budget_reason})")

    def _check_conflicts(self, parts: tuple[str, ...], kind: str, name: str) -> None:
        prefixes = [parts[:i] for i in range(1, len(parts))]
        if any(p in self._files for p in prefixes):
            raise ArchiveRejected(f"member nests under a file member: {_show(name)}")
        if kind == "file":
            if parts in self._files:
                raise ArchiveRejected(f"duplicate file member: {_show(name)}")
            if parts in self._dirs:
                raise ArchiveRejected(f"file member collides with a directory: {_show(name)}")
            self._files.add(parts)
        elif parts:
            if parts in self._files:
                raise ArchiveRejected(f"directory member collides with a file: {_show(name)}")
            self._dirs.add(parts)
        self._dirs.update(prefixes)

    def _check_existing(self, parts: tuple[str, ...], kind: str, name: str) -> None:
        """Validate *parts* against what the destination already holds, never following a link.

        Every existing component on the way must be a real directory (a link is refused,
        in-tree or not: extraction never writes through one). At a file member's own name
        a directory is refused; anything else there is replaced at write time, and a
        single-link regular file's blocks are credited to the free-space budget.
        """
        current = self.root
        for depth, part in enumerate(parts, 1):
            current = current / part
            prefix = parts[:depth]
            if prefix in self._real_dirs:
                continue
            try:
                st = os.lstat(current)
            except FileNotFoundError:
                return  # nothing below a missing component exists either
            except OSError as exc:
                if exc.errno == errno.ENAMETOOLONG:
                    raise ArchiveRejected(
                        f"member name too long for the destination: {_show(name)}") from None
                raise
            if depth == len(parts) and kind == "file":
                if stat.S_ISDIR(st.st_mode):
                    raise ArchiveRejected(
                        f"file member would replace a directory in the destination: {_show(name)}")
                if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                    self.reclaimable += _freed_by_unlink(st)
                return
            if stat.S_ISLNK(st.st_mode):
                raise ArchiveRejected(
                    f"member path crosses a link already in the destination: {_show(name)}")
            if not stat.S_ISDIR(st.st_mode):
                raise ArchiveRejected(
                    f"member path runs through a non-directory already in the destination: "
                    f"{_show(name)}")
            self._real_dirs.add(prefix)


def _free_space(dest: Path) -> int | None:
    try:
        return int(shutil.disk_usage(dest).free)
    except OSError:
        return None


def _contained(root: Path, parts: tuple[str, ...], kind: str, name: str) -> Path:
    """Require ``root/parts`` to stay inside *root* (defence in depth over _check_existing).

    A file member's PARENT is resolved and its own name joined lexically: a link at the
    final component is replaced, not followed, so resolving through it would be wrong.
    """
    if kind == "file":
        parent = root.joinpath(*parts[:-1]).resolve()
        if parent != root and root not in parent.parents:
            raise ArchiveRejected(f"member resolves outside the destination: {_show(name)}")
        return parent / parts[-1]
    target = root.joinpath(*parts).resolve()
    if target == root or root not in target.parents:
        raise ArchiveRejected(f"member resolves outside the destination: {_show(name)}")
    return target


class _Progress:
    """Whether the write phase has changed the destination yet (for ``partial``)."""

    touched = False


def _ensure_dirs(root: Path, parts: tuple[str, ...], name: str, progress: _Progress) -> Path:
    """Create ``root/parts`` one real directory at a time; refuse anything else in the way."""
    current = root
    for part in parts:
        current = current / part
        try:
            os.mkdir(current)
            progress.touched = True
            continue
        except FileExistsError:
            pass
        if not stat.S_ISDIR(os.lstat(current).st_mode):  # a link lstat()s as S_IFLNK
            raise ArchiveRejected(
                f"destination changed during extraction under {_show(name)}")
    return current


def _clear_final(target: Path, name: str, progress: _Progress) -> None:
    """Unlink whatever holds a file member's name, so the file is created fresh.

    A link there is removed (not followed), a hardlinked name is split off (writing through
    it would change the other name too), a special file is replaced.
    """
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode):
        raise ArchiveRejected(f"destination changed during extraction at {_show(name)}")
    progress.touched = True
    os.unlink(target)


def _write_capped(src: BinaryIO, target: Path, written: int, budget: int, name: str) -> int:
    """Stream *src* to a NEW *target*, counting against *budget*; remove it on any failure."""
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
             | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    fd = os.open(target, flags, 0o666)
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = src.read(_CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > budget:
                    raise ArchiveRejected(
                        f"archive expands past {budget} bytes while streaming {_show(name)}")
                out.write(chunk)
    except BaseException:
        with suppress(OSError):
            target.unlink()
        raise
    return written


def _extract_plan(plan: _Planner,
                  open_member: Callable[[_Entry], BinaryIO | None]) -> list[tuple[str, ...]]:
    """Write every planned entry; return the parts of each file written, in archive order."""
    progress = _Progress()
    files: list[tuple[str, ...]] = []
    written = 0
    try:
        for entry in plan.entries:
            if not entry.parts:
                continue  # "./" — the destination itself
            if entry.kind == "dir":
                _ensure_dirs(plan.root, entry.parts, entry.name, progress)
                continue
            parent = _ensure_dirs(plan.root, entry.parts[:-1], entry.name, progress)
            target = parent / entry.parts[-1]
            src = open_member(entry)
            if src is None:
                raise ArchiveRejected(f"regular member has no data: {_show(entry.name)}")
            with src:
                _clear_final(target, entry.name, progress)
                progress.touched = True
                written = _write_capped(src, target, written, plan.budget, entry.name)
            files.append(entry.parts)
    except ArchiveRejected as exc:
        exc.partial = exc.partial or progress.touched
        raise
    except _CORRUPT as exc:
        raise ArchiveRejected(f"archive is corrupt or truncated: {exc}",
                              partial=progress.touched) from exc
    except OSError as exc:
        # The destination refused a write the pre-scan could not foresee (permissions,
        # a full disk, a name the filesystem rejects): a named refusal that says whether
        # anything landed, never a bare traceback.
        raise ArchiveRejected(f"could not write the destination: {exc.strerror or exc}",
                              partial=progress.touched) from exc
    return files


def _prepare_dest(dest: Path) -> Path:
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    return dest.resolve()


def _windows_file_usn(descriptor: int) -> int | None:
    """Return the NTFS Update Sequence Number for *descriptor* on Windows, or None.

    Windows Server's coarse clock tick (~15.6 ms) can leave ``(st_mtime_ns, st_ctime_ns)``
    unchanged across a fast same-size in-place overwrite, whereas NTFS advances ``Usn`` on
    every data write regardless of clock resolution.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        import msvcrt
        import struct
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.DeviceIoControl.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        )
        kernel32.DeviceIoControl.restype = wintypes.BOOL
        handle = msvcrt.get_osfhandle(descriptor)  # type: ignore[attr-defined]
        in_buf = struct.pack("<HH", 2, 3)
        out_buf = ctypes.create_string_buffer(128)
        returned = wintypes.DWORD(0)
        ok = kernel32.DeviceIoControl(
            wintypes.HANDLE(handle),
            0x000900EB,  # FSCTL_READ_FILE_USN_DATA
            in_buf,
            len(in_buf),
            out_buf,
            len(out_buf),
            ctypes.byref(returned),
            None,
        )
        if not ok or returned.value < 32:
            return None
        major = struct.unpack_from("<H", out_buf.raw, 4)[0]
        if major not in (2, 3):
            return None
        usn_offset = 24 if major == 2 else 40
        if returned.value < usn_offset + 8:
            return None
        return int(struct.unpack_from("<q", out_buf.raw, usn_offset)[0])
    except Exception:  # noqa: BLE001
        return None


@dataclass(frozen=True)
class ArchiveSnapshot:
    """Private bytes for one validation/use scope, never a durable identity token."""

    path: Path
    sha256: str
    size: int


@contextmanager
def snapshot_archive(path: Path, *, max_bytes: int,
                     expected_sha256: str | None = None) -> Iterator[ArchiveSnapshot]:
    """Copy a bounded regular file into a private validation/use scope.

    Validate and consume ``snapshot.path`` inside the context, never reopen the
    original pathname. Changes to the original after copying cannot change these
    bytes. If validation happened before this context (for example approval on a
    prior boot), supply its trusted SHA-256; stat identity alone is insufficient.
    Without that digest this captures bytes to validate now, not proof they were
    unchanged since an earlier check. This creates no archive members or services.

    The caller owns the process/user boundary: another process with the same UID
    and arbitrary access to this process's private files is outside this contract.
    """
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError("invalid archive snapshot byte limit")
    if (expected_sha256 is not None and (not isinstance(expected_sha256, str)
            or re.fullmatch(r"[0-9a-f]{64}", expected_sha256) is None)):
        raise ValueError("invalid archive snapshot digest")
    source = Path(path)
    before = source.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ArchiveRejected("archive snapshot source is not a regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(source, flags | getattr(os, "O_BINARY", 0))
    try:
        opened = os.fstat(descriptor)
        if (not stat.S_ISREG(opened.st_mode)
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)):
            raise ArchiveRejected("archive snapshot source changed while opening")
        if opened.st_size > max_bytes:
            raise ArchiveRejected("archive snapshot exceeds the bytes cap")
        usn_before = _windows_file_usn(descriptor)
        with tempfile.TemporaryDirectory(prefix="nerva-archive-snapshot-") as temporary:
            private = Path(temporary) / source.name
            digest = hashlib.sha256()
            size = 0
            with private.open("xb") as output:
                os.chmod(private, 0o600)
                while True:
                    block = os.read(descriptor, min(_CHUNK, max_bytes - size + 1))
                    if not block:
                        break
                    size += len(block)
                    if size > max_bytes:
                        raise ArchiveRejected("archive snapshot exceeds the bytes cap")
                    digest.update(block)
                    output.write(block)
            after = os.fstat(descriptor)
            usn_after = _windows_file_usn(descriptor)
            if ((opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns)
                    != (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                    or size != opened.st_size
                    or (usn_before is not None and usn_after is not None and usn_before != usn_after)):
                raise ArchiveRejected("archive snapshot source changed while copying")
            identity = digest.hexdigest()
            if expected_sha256 is not None and identity != expected_sha256:
                raise ArchiveRejected("archive snapshot differs from expected digest")
            os.close(descriptor)
            descriptor = -1
            yield ArchiveSnapshot(private, identity, size)
    finally:
        if descriptor >= 0:
            os.close(descriptor)


# ── tar ────────────────────────────────────────────────────────────
_TAR_HEADER_TYPES = (tarfile.XHDTYPE, tarfile.XGLTYPE, tarfile.SOLARIS_XHDTYPE,
                     tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK)


class _GuardedTarInfo(tarfile.TarInfo):
    """A TarInfo that refuses what tarfile would otherwise read or trust blindly.

    * A PAX / GNU long-name header payload over ``_MAX_HEADER_PAYLOAD`` (or all of them
      past ``_MAX_HEADER_TOTAL``) is refused from its declared size, before tarfile reads
      the payload into memory.
    * Sparse members (GNU ``S`` headers and PAX ``GNU.sparse.*`` records) are refused: the
      sparse map is read into memory unbounded, and Nerva never writes one.
    * A corrupt or truncated header part-way through the archive is refused. tarfile's
      default is to treat it as the end of the archive — a quietly shortened tree.

    ``_proc_member`` and ``_proc_gnusparse_*`` are tarfile internals (stable since 3.2);
    ``tests/test_archive_safe.py`` fails loudly if a Python release renames them.
    """

    @classmethod
    def fromtarfile(cls, tarfile_obj):
        try:
            return super().fromtarfile(tarfile_obj)
        except (tarfile.InvalidHeaderError, tarfile.TruncatedHeaderError) as exc:
            raise ArchiveRejected(f"archive is corrupt or truncated: {exc}") from None

    def _proc_member(self, tarfile_obj):
        if self.type in _TAR_HEADER_TYPES:
            if self.size > _MAX_HEADER_PAYLOAD:
                raise ArchiveRejected(
                    f"tar header payload of {self.size} bytes refused "
                    f"(limit {_MAX_HEADER_PAYLOAD})")
            total = getattr(tarfile_obj, "_nerva_header_bytes", 0) + self.size
            if total > _MAX_HEADER_TOTAL:
                raise ArchiveRejected(
                    f"tar header payloads exceed {_MAX_HEADER_TOTAL} bytes in total")
            tarfile_obj._nerva_header_bytes = total
        elif self.type == tarfile.GNUTYPE_SPARSE:
            raise ArchiveRejected(f"sparse member refused: {_show(self.name)}")
        return super()._proc_member(tarfile_obj)

    def _refuse_sparse(self, *_args, **_kwargs):
        raise ArchiveRejected("sparse member refused (PAX GNU.sparse records)")

    _proc_gnusparse_00 = _proc_gnusparse_01 = _proc_gnusparse_10 = _refuse_sparse


def _tar_kind(member: tarfile.TarInfo) -> str:
    if member.isdir():
        return "dir"
    if member.type == tarfile.GNUTYPE_SPARSE or member.sparse is not None:
        raise ArchiveRejected(f"sparse member refused: {_show(member.name)}")
    if member.isreg():
        return "file"
    if member.issym():
        raise ArchiveRejected(f"symlink member refused: {_show(member.name)}")
    if member.islnk():
        raise ArchiveRejected(f"hardlink member refused: {_show(member.name)}")
    if member.ischr() or member.isblk():
        raise ArchiveRejected(f"device member refused: {_show(member.name)}")
    if member.isfifo():
        raise ArchiveRejected(f"fifo member refused: {_show(member.name)}")
    raise ArchiveRejected(f"unsupported member type {member.type!r}: {_show(member.name)}")


def _drain_padding(fileobj) -> None:
    """Read past the end-of-archive marker: zeros only, and not unboundedly many.

    This is also what makes gzip check the stream's CRC32 and length (it does so only on
    reaching its trailer, which the member walk never does).
    """
    seen = 0
    while True:
        chunk = fileobj.read(_CHUNK)
        if not chunk:
            return
        seen += len(chunk)
        if chunk.count(0) != len(chunk) or seen > _MAX_TRAILING_PADDING:
            raise ArchiveRejected(
                "archive is corrupt or truncated: data after the end-of-archive marker")


def extract_tar(tar: tarfile.TarFile, dest: Path, *,
                limits: ArchiveLimits = DEFAULT_LIMITS) -> int:
    """Extract *tar* into *dest* (regular files and directories only); return files written.

    Raises :class:`ArchiveRejected` — before writing anything — on an unsafe name, a
    link/device/fifo/sparse member, a file/directory conflict or duplicate (within the
    archive or with the destination), a count or byte cap, an oversized header, or a
    corrupt stream; and while streaming if a member yields more than the byte budget or
    the data cannot be read (then with ``partial=True``). Members are read lazily, so a
    count bomb stops at ``max_members + 1``. Prefer :func:`extract_tar_path`, which also
    guards the first header (read while the archive is opened).
    """
    return len(_extract_tar(tar, dest, limits))


def _extract_tar(tar: tarfile.TarFile, dest: Path, limits: ArchiveLimits,
                 last_wins: Collection[str] = (),
                 superseded: list[tuple[str, ...]] | None = None,
                 exclude_top: Collection[str] = (),
                 excluded: list[tuple[str, ...]] | None = None) -> list[tuple[str, ...]]:
    if not (isinstance(tar.tarinfo, type) and issubclass(tar.tarinfo, _GuardedTarInfo)):
        tar.tarinfo = _GuardedTarInfo  # guard every header read from here on
    root = _prepare_dest(dest)
    plan = _Planner(root, limits, last_wins, exclude_top)
    try:
        for member in tar:  # lazy: TarFile iteration reads one header at a time
            plan.add(member.name, _tar_kind(member), member.size, member)
        _drain_padding(tar.fileobj)
    except _CORRUPT as exc:
        raise ArchiveRejected(f"archive is corrupt or truncated: {exc}") from exc
    plan.finish()
    if superseded is not None:
        superseded.extend(plan.superseded)
    if excluded is not None:
        excluded.extend(plan.excluded)
    return _extract_plan(plan, lambda entry: tar.extractfile(entry.ref))


def extract_tar_path(path: Path, dest: Path, *, limits: ArchiveLimits = DEFAULT_LIMITS,
                     compression: str = "*", last_wins: Collection[str] = (),
                     superseded: list[tuple[str, ...]] | None = None,
                     exclude_top: Collection[str] = (),
                     excluded: list[tuple[str, ...]] | None = None) -> list[tuple[str, ...]]:
    """Open the tar at *path* with every header guarded and extract it into *dest*.

    *exclude_top* names top-level entries never written (their file members are listed
    in *excluded*); everything else about them is validated and counted as usual.

    Returns the parts of each regular file written, in archive order. *compression* is
    the ``tarfile.open`` suffix (``"gz"``, or ``"*"`` to detect). A file that is not a
    readable archive raises :class:`ArchiveRejected`, like any other refusal.
    *last_wins* names top-level files whose repeats are not refused: the last one is
    written and the parts of each earlier one are appended to *superseded*
    (:class:`_Planner`).
    """
    try:
        with tarfile.open(path, f"r:{compression}", tarinfo=_GuardedTarInfo) as tar:
            return _extract_tar(tar, dest, limits, last_wins, superseded, exclude_top, excluded)
    except _CORRUPT as exc:  # raised while opening; _extract_tar maps its own
        raise ArchiveRejected(f"archive is corrupt or truncated: {exc}") from exc


def tar_listing(path: Path, *, compression: str = "gz",
                limits: ArchiveLimits = DEFAULT_LIMITS) -> tuple[dict[str, str], list[tuple[str, str, int]]]:
    """Read a tar's headers without writing anything: its PAX global header and, for each
    member, ``(name, kind, mode)`` with *kind* ``"file"`` or ``"dir"``. The same member
    refusals as extraction apply (links, devices, sparse files, oversized headers), plus
    the member-count cap. Names are as stored; extraction still normalizes them."""
    members: list[tuple[str, str, int]] = []
    try:
        with tarfile.open(path, f"r:{compression}", tarinfo=_GuardedTarInfo) as tar:
            for member in tar:
                if len(members) >= limits.max_members:
                    raise ArchiveRejected(f"more than {limits.max_members} members")
                members.append((member.name, _tar_kind(member), member.mode))
            _drain_padding(tar.fileobj)
            return dict(tar.pax_headers), members
    except _CORRUPT as exc:
        raise ArchiveRejected(f"archive is corrupt or truncated: {exc}") from exc


# ── zip ────────────────────────────────────────────────────────────
_ZIP_ENCRYPTED = 0x1


def iter_tar_bytes(data: bytes, *, max_file_bytes: int) -> Iterator[tuple[tarfile.TarInfo, bytes | None]]:
    """The members of the uncompressed tar held in *data*, each with its content, read in memory:
    nothing is written and no name is checked here, so the caller does both. ``None`` is the content
    of what is no regular file; a file larger than *max_file_bytes* comes cut at one byte past it.
    Several archives written one after another are read as one. ``tarfile.TarError``, ``EOFError``
    or ``ValueError`` when the bytes are not a tar."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:", ignore_zeros=True) as tar:
        for member in tar if data else ():
            stream = tar.extractfile(member) if member.isreg() else None
            yield member, stream.read(max_file_bytes + 1) if stream is not None else None


def zip_names_and_member(data: bytes, member: str, *, max_bytes: int) -> tuple[set[str], bytes]:
    """The names in a zip held in memory, and the bytes of *member* when it says it is smaller
    than *max_bytes* (else ``b""``). Nothing is written; a broken zip raises as ``zipfile`` does."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = set(archive.namelist())
        small = member in names and archive.getinfo(member).file_size < max_bytes
        return names, archive.read(member) if small else b""


def _zip_kind(info: zipfile.ZipInfo) -> str:
    mode = (info.external_attr >> 16) & 0xFFFF
    ftype = stat.S_IFMT(mode)
    if ftype == stat.S_IFLNK:
        raise ArchiveRejected(f"symlink entry refused: {_show(info.filename)}")
    if ftype in (stat.S_IFCHR, stat.S_IFBLK):
        raise ArchiveRejected(f"device entry refused: {_show(info.filename)}")
    if ftype == stat.S_IFIFO:
        raise ArchiveRejected(f"fifo entry refused: {_show(info.filename)}")
    if ftype == stat.S_IFSOCK:
        raise ArchiveRejected(f"socket entry refused: {_show(info.filename)}")
    if info.flag_bits & _ZIP_ENCRYPTED:
        raise ArchiveRejected(f"encrypted entry refused: {_show(info.filename)}")
    if info.is_dir() or ftype == stat.S_IFDIR:
        return "dir"
    return "file"


def extract_zip(zf: zipfile.ZipFile, dest: Path, *,
                limits: ArchiveLimits = DEFAULT_LIMITS) -> int:
    """Extract *zf* into *dest* under the same rules as :func:`extract_tar`.

    ``ZipFile.extractall`` is never used: it silently rewrites unsafe names instead
    of refusing them, and writes a symlink entry as a file holding its target path.
    """
    return len(_extract_zip(zf, dest, limits))


def _extract_zip(zf: zipfile.ZipFile, dest: Path,
                 limits: ArchiveLimits) -> list[tuple[str, ...]]:
    root = _prepare_dest(dest)
    infos = zf.infolist()
    if len(infos) > limits.max_members:
        raise ArchiveRejected(f"archive has more than {limits.max_members} members")
    plan = _Planner(root, limits)
    for info in infos:
        plan.add(info.filename, _zip_kind(info), info.file_size, info)
    plan.finish()
    return _extract_plan(plan, lambda entry: zf.open(entry.ref, "r"))


def extract_zip_bytes(data: bytes, dest: Path, *,
                      limits: ArchiveLimits = DEFAULT_LIMITS) -> list[tuple[str, ...]]:
    """Extract the zip held in *data* into *dest*; return each file's parts, in archive order.

    Bytes that are not a readable zip raise :class:`ArchiveRejected`, like any other
    refusal (an upload route maps it to a 400, not a 500).
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(data), "r")
    except (*_CORRUPT, ValueError) as exc:
        raise ArchiveRejected(f"archive is corrupt or not a zip: {exc}") from exc
    with zf:
        return _extract_zip(zf, dest, limits)


class ZipMemberReader:
    """Bounded in-memory ZIP member reader for container formats (.xlsx, .ods, .odt, .epub).

    Pre-scans all entries with :func:`_zip_kind` and :func:`normalize_member` (refusing
    symlinks, special entries, encrypted members, traversal names, and declared-size bombs)
    without writing anything to disk, and meters uncompressed bytes while streaming each
    requested member.
    """

    def __init__(
        self,
        source: Path | BinaryIO,
        *,
        limits: ArchiveLimits,
        max_member_bytes: int | None = None,
    ) -> None:
        self._limits = limits
        self._max_member_bytes = (
            limits.max_bytes if max_member_bytes is None else min(int(max_member_bytes), limits.max_bytes)
        )
        self._total_read = 0
        try:
            zf = zipfile.ZipFile(str(source) if isinstance(source, Path) else source, "r")
        except (*_CORRUPT, ValueError, OSError) as exc:
            raise ArchiveRejected(f"archive is corrupt or not a zip: {exc}") from exc
        try:
            infos = zf.infolist()
            if len(infos) > limits.max_members:
                raise ArchiveRejected(f"archive has more than {limits.max_members} members")
            declared = 0
            by_name: dict[str, zipfile.ZipInfo] = {}
            for info in infos:
                kind = _zip_kind(info)
                parts = normalize_member(info.filename, allow_root=(kind == "dir"))
                if kind == "file" and parts:
                    declared += max(0, int(info.file_size))
                    if declared > limits.max_bytes:
                        raise ArchiveRejected(
                            f"archive expands past {limits.max_bytes} bytes (the configured bytes cap)"
                        )
                    canonical = "/".join(parts)
                    by_name[canonical] = info
            self._zf = zf
            self._by_name = by_name
        except BaseException:
            zf.close()
            raise

    def __enter__(self) -> ZipMemberReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self._zf.close()

    def has(self, name: str) -> bool:
        try:
            key = "/".join(normalize_member(name))
        except ArchiveRejected:
            return False
        return key in self._by_name

    def names(self) -> list[str]:
        return sorted(self._by_name)

    def read(self, name: str, *, limit: int | None = None) -> bytes:
        key = "/".join(normalize_member(name))
        info = self._by_name.get(key)
        if info is None:
            raise ArchiveRejected(f"missing zip member: {_show(name)}")
        cap = self._max_member_bytes if limit is None else min(int(limit), self._limits.max_bytes)
        if info.file_size > cap:
            raise ArchiveRejected(f"zip member exceeds {cap} bytes: {_show(name)}")
        chunks: list[bytes] = []
        member_read = 0
        try:
            with self._zf.open(info, "r") as handle:
                while True:
                    piece = handle.read(65536)
                    if not piece:
                        break
                    member_read += len(piece)
                    self._total_read += len(piece)
                    if member_read > cap or self._total_read > self._limits.max_bytes:
                        raise ArchiveRejected(f"zip stream exceeded byte cap reading {_show(name)}")
                    chunks.append(piece)
        except _CORRUPT as exc:
            raise ArchiveRejected(f"archive is corrupt or truncated: {exc}") from exc
        return b"".join(chunks)


# ── producing side ─────────────────────────────────────────────────
@contextmanager
def atomic_write(path: Path, *, mode: int = 0o600) -> Iterator[BinaryIO]:
    """Write *path* all-or-nothing: a sibling temp file, fsynced, then ``os.replace``.

    On any exception the temp file is removed and an existing *path* is untouched —
    a failed backup no longer destroys (or impersonates) a good one. The temp name
    starts with ``.`` and ends ``.tmp-<hex>``, so archive globs never list it. The
    file is created owner-only (*mode*, default ``0o600``).
    """
    path = Path(path)
    tmp = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
    flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL
             | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    fd = os.open(tmp, flags, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            yield fh
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            tmp.unlink()
        raise
    _fsync_dir(path.parent)


def _fsync_dir(directory: Path) -> None:
    """Best effort: persist the rename itself (POSIX only; a no-op elsewhere)."""
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def is_temp_name(name: str, prefix: str) -> bool:
    """True for an :func:`atomic_write` temp file of an archive named ``prefix…``."""
    return name.startswith("." + prefix) and ".tmp-" in name


def _is_link_like(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink():
            return True
        is_junction = getattr(entry, "is_junction", None)
        if is_junction is not None and is_junction():
            return True
        attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        return bool(reparse and attributes & reparse)
    except OSError:
        return True


def collect_regular_files(root: Path) -> tuple[list[Path], int]:
    """Every regular file under *root*, sorted, never following a link; plus links skipped.

    The export side of an archive: a symlink (or junction) planted in the tree is
    skipped — neither archived as a link nor followed — so it cannot pull an arbitrary
    file in. *root* itself may be a link (a relocated data root). Unreadable
    directories are skipped with a warning, as the ``rglob`` this replaces did.
    """
    root = Path(root)
    files: list[Path] = []
    skipped = 0
    stack: list[Path] = [root]
    while stack:
        directory = stack.pop()
        try:
            with os.scandir(directory) as it:
                entries = list(it)
        except OSError:
            logger.warning("archive export: cannot read a directory; skipped")
            continue
        for entry in entries:
            if _is_link_like(entry):
                skipped += 1
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    files.append(Path(entry.path))
            except OSError:
                continue
    files.sort(key=lambda p: p.relative_to(root).as_posix())
    return files, skipped


def write_tar_gz(
    path: Path,
    *,
    files: Collection[tuple[Path, str]] = (),
    blobs: Collection[tuple[str, bytes]] = (),
    mode: int = 0o600,
) -> int:
    """Atomically write a ``.tar.gz`` archive at *path* from safe regular files and byte blobs."""
    now = int(os.path.getmtime(files[0][0])) if files else 0
    with atomic_write(path, mode=mode) as fh, tarfile.open(fileobj=fh, mode="w:gz") as tar:
        for src_path, arcname in files:
            safe_arc = "/".join(normalize_member(arcname))
            tar.add(src_path, arcname=safe_arc, recursive=False)
        for arcname, data in blobs:
            safe_arc = "/".join(normalize_member(arcname))
            info = tarfile.TarInfo(safe_arc)
            info.size = len(data)
            info.mtime = now
            tar.addfile(info, io.BytesIO(data))
    return Path(path).stat().st_size

