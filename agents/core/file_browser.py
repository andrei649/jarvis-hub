"""file_browser.py — the owner's HUD file browser over approved folders (G21 · H142).

The HUD's Files panel browses, previews, downloads and uploads files in a short list of
folders the owner approved, and asks the decision inbox before anything is renamed or
deleted. It is a door onto the owner's disk, so every rule refuses by default:

* **Approved folders only.** ``JARVIS_FILE_BROWSER_DIRS`` (``os.pathsep``-separated,
  absolute, existing directories); unset, the hub's own work folders that exist
  (``<data>/workspace``, ``<data>/outputs``, ``<data>/reports``). A folder that is, or
  contains, a protected place (``/``, the home directory, the data root, the code
  checkout, ``security``/``tokens``/``vault``/``secrets``/``config`` under the data root),
  or lies inside one or inside a private home folder (``~/.ssh``, ``~/.gnupg``,
  ``~/.config`` …), is dropped with a warning — the same policy as channel media delivery
  (``channels.media_delivery``). So is a folder that is itself a link, one that is, holds or
  lies in code the hub loads (the checkout, the interpreter's prefix and site-packages,
  ``<data>/skills``, ``<data>/plugins``), and one under a hidden folder below the data root
  (review m1). Where the platform has no ``openat``/``O_NOFOLLOW`` (Windows) no folder is
  approved at all: the browser fails closed. The Nerva Workspace's company data is never a root either
  (``workspace.config.hub_roots_without_workspace``). A folder is addressed by an opaque
  id; a request never carries an absolute path.
* **No escape.** A path is relative to its folder, ``/``-separated, with no empty, ``.``
  or ``..`` component, no backslash and no control character. It is opened one component
  at a time from the folder, each relative to the directory opened before it and with
  ``O_NOFOLLOW`` (``openat`` beneath, as ``media_delivery._open_beneath``): a symlink is
  never followed, and a folder swapped for a link mid-walk fails the walk. A file is
  opened non-blocking (a FIFO cannot hold the call), must be the very file the walk
  checked (inode and device), and a file with more than one name (a hard link, which can
  carry a protected file into an approved folder) is never read or downloaded.
* **Never credentials.** A name is refused — not listed, not read, not written, not
  created — when it is hidden (``.env``, ``.ssh``, ``.git`` …), looks like a secret by the
  file tools' policy (``file_tools.looks_secret_name``: ``*.pem``, ``id_rsa``,
  ``api_key.txt``, ``credentials.json`` …) or the media policy (``*token*``, ``passw*``),
  names a credential folder (``security``, ``tokens``, ``vault``, ``secrets``, ``keys``,
  ``ssh``, ``gnupg`` …) or is a data store (``*.db``, ``*.sqlite``, ``*.enc``, WAL and
  journal files). A listing counts what it hid without naming it. Names that load code
  (``*.pth``, ``sitecustomize.py``/``usercustomize.py``, ``*.so``/``*.dylib``/``*.dll``/``*.pyd``)
  may be read but are never created or renamed to.
* **Bounded.** A listing holds at most :data:`MAX_LIST_ENTRIES`; a preview at most
  :data:`PREVIEW_BYTES`; a download or an upload at most ``JARVIS_FILE_BROWSER_MAX_BYTES``
  (100 MiB by default, never above 1 GiB).
* **Writes.** An upload or a new folder is created in an approved folder and never
  replaces anything by itself (``exists``): the upload is written to a hidden temporary file
  and linked into place without overwriting. The refusal shows the file that is there and a
  mark of it (:func:`mark_of`); an upload sent again with that mark is the owner's yes to
  replace this very file, which first goes to the trash (``os_trash``), whole and recoverable.
  A file that changed since, or a place without a trash, is refused with nothing changed.
* **A rename, a move or a delete is never applied by a request**: it is queued as a
  ``files.rename`` / ``files.move`` / ``files.delete`` card at the approval
  queue's irreversible tier (``autonomy.irreversible``; governed intake, so the Action
  Kernel mediates it when task mediation is on) and applied only from a human's accept,
  after the target is re-walked and found to be the same file the card showed (inode,
  device, size and modification time); anything else is ``changed_since_request``. A
  folder is deleted only when it is empty. A move goes to another approved folder; what has
  the name there stays unless the card names it as the file to replace, and that one goes to
  the trash. To another disk a file is copied whole first and removed here last.
* **To the trash** (H184): a ``files.trash`` card, pinned and applied like a delete, puts a file or a
  whole folder in the trash of the computer; where there is none it is refused, never deleted instead.
  **Show in folder** (:func:`shown_path`) only names the checked path for ``os_reveal``.

Refusals are bounded reason codes (:data:`REASONS`), never an echo of the request.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import logging
import os
import re
import stat
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agents.core import os_trash
from agents.core.env_config import env_int, env_str

logger = logging.getLogger("jarvis.file_browser")

DIRS_ENV = "JARVIS_FILE_BROWSER_DIRS"
MAX_BYTES_ENV = "JARVIS_FILE_BROWSER_MAX_BYTES"
DEFAULT_MAX_BYTES = 100 * 1024 * 1024
MAX_BYTES_CEILING = 1024 * 1024 * 1024
PREVIEW_BYTES = 256 * 1024
MAX_LIST_ENTRIES = 2000
MAX_REL_CHARS = 1024
MAX_PARTS = 64
MAX_NAME_CHARS = 255
CHUNK = 64 * 1024

#: One replace at a time in this hub: from the last look at the file that goes to the new one in its
#: place. Two requests with the mark of one file are then one yes, not two.
_replacing = threading.RLock()

#: A move to another disk copies the file whatever its size: no request waits for it.
MAX_MOVE_BYTES = 1 << 62

KIND_DELETE = "files.delete"
KIND_RENAME = "files.rename"
KIND_MOVE = "files.move"
KIND_TRASH = "files.trash"
APPROVAL_KINDS = (KIND_DELETE, KIND_RENAME, KIND_MOVE, KIND_TRASH)

#: reason → (HTTP status, what the owner is told). The request is never echoed.
REASONS: dict[str, tuple[int, str]] = {
    "unknown_root": (404, "that folder is not an approved folder"),
    "root_changed": (409, "the approved folders changed since the request"),
    "bad_path": (400, "the path is not a plain relative path"),
    "bad_name": (400, "the name is not a plain file or folder name"),
    "denied_name": (403, "that name is never shown or written (credentials, keys, data stores, hidden files)"),
    "not_found": (404, "it does not exist"),
    "symlink": (403, "it is a link, and links are never followed"),
    "hard_link": (403, "it has other names (hard links), so where it really lives cannot be checked"),
    "not_a_directory": (400, "it is not a folder"),
    "not_a_file": (400, "it is not a regular file"),
    "too_large": (413, "it is larger than the file browser's limit"),
    "not_showable": (415, "it is not a picture, sound or video that a browser can show"),
    "too_large_to_show": (413, "it is too large to be shown here; it can be downloaded"),
    "exists": (409, "something with that name already exists"),
    "not_empty": (409, "the folder is not empty"),
    "unreadable": (500, "it could not be read"),
    "unwritable": (500, "it could not be written"),
    "changed_since_request": (409, "it changed since the request"),
    "no_trash": (409, "it cannot be kept in the trash of the computer, so it stays as it is"),
    "not_this_computer": (409, "only a browser on the computer Nerva runs on can open a folder there"),
    "no_desktop": (409, "no folder can be opened on the computer Nerva runs on"),
    "stopped": (403, "the Action Kernel does not let Nerva change files now (is the emergency stop on?)"),
    "same_place": (409, "it is already in that folder"),
    "into_itself": (400, "a folder cannot be moved into itself"),
    "other_disk": (409, "a folder can only be moved on its own disk; move its files instead"),
    "source_left": (500, "the copy is in the new folder, but the original could not be removed"),
    "payload_invalid": (400, "the request is not one the file browser made"),
}


class FileBrowserError(Exception):
    """A refusal; ``reason`` is a bounded public code from :data:`REASONS`."""

    def __init__(self, reason: str, **facts: Any) -> None:
        self.reason = reason if reason in REASONS else "bad_path"
        self.facts = facts      # what the owner needs to choose: never contents, never the request
        super().__init__(self.reason)

    @property
    def status(self) -> int:
        return REASONS[self.reason][0]

    def payload(self) -> dict:
        facts = dict(self.facts)
        because = facts.pop("because", None)
        detail = REASONS[self.reason][1] + (f": {because}" if because else "")
        return {**facts, "error": self.reason, "detail": detail}


# ── the denylist ───────────────────────────────────────────────────────────────

#: Folder (or file) names that hold credentials or the hub's private state.
DENIED_NAMES = frozenset({
    "security", "tokens", "token", "vault", "vaults", "secrets", "secret", "keys", "keyring",
    "keyrings", "ssh", "gnupg", "gpg", "credentials", "pairing", "mcp-tokens", "auth.json",
    "config.yaml", "settings.db", "skill_ledger",
})
_STORE_SUFFIX = re.compile(r"(\.(db|sqlite|sqlite3|db3|enc|kdbx|wal)|-(wal|shm|journal))$")


def denied_name(name: str) -> bool:
    """True when *name* is never listed, read or written (see the module doc)."""
    from agents.core.channels.media_delivery import _SECRET_NAME
    from agents.core.file_tools import looks_secret_name

    lowered = str(name or "").lower()
    if not lowered or lowered.startswith("."):
        return True
    return (lowered in DENIED_NAMES or looks_secret_name(name) or bool(_SECRET_NAME.search(lowered))
            or bool(_STORE_SUFFIX.search(lowered)))


#: Review m1 — names that load code when they sit where an interpreter looks: never
#: created or renamed to here, even inside an approved folder.
_CODE_SUFFIX = re.compile(r"\.(pth|so|dylib|dll|pyd)$|^(sitecustomize|usercustomize)\.pyc?$")


def denied_write_name(name: str) -> bool:
    """True when *name* may be read but never created here (code-loading names)."""
    return denied_name(name) or bool(_CODE_SUFFIX.search(str(name or "").lower()))


def _check_write_name(name: object) -> str:
    name = _check_name(name)
    if denied_write_name(name):
        raise FileBrowserError("denied_name")
    return name


def _check_name(name: object, *, reason: str = "bad_name") -> str:
    if (not isinstance(name, str) or not name or len(name) > MAX_NAME_CHARS or name in {".", ".."}
            or len(name.encode("utf-8", "surrogatepass")) > MAX_NAME_CHARS
            or "/" in name or "\\" in name or name != name.strip()
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)):
        raise FileBrowserError(reason)
    if denied_name(name):
        raise FileBrowserError("denied_name")
    return name


def split_path(rel: object) -> tuple[str, ...]:
    """A request path as its checked components; ``""`` is the folder itself."""
    if rel is None:
        rel = ""
    if not isinstance(rel, str) or len(rel) > MAX_REL_CHARS or rel.startswith("/") or "\\" in rel:
        raise FileBrowserError("bad_path")
    text = rel[:-1] if rel.endswith("/") else rel
    if not text:
        return ()
    parts = tuple(text.split("/"))
    if len(parts) > MAX_PARTS:
        raise FileBrowserError("bad_path")
    for part in parts:
        _check_name(part, reason="bad_path")
    return parts


# ── approved folders ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Root:
    id: str
    path: Path
    label: str

    def view(self) -> dict:
        return {"id": self.id, "label": self.label, "path": str(self.path)}


def max_bytes() -> int:
    return min(env_int(MAX_BYTES_ENV, DEFAULT_MAX_BYTES, minimum=1), MAX_BYTES_CEILING)


def _root_id(path: Path) -> str:
    return "r" + hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:12]


def _default_dirs() -> list[str]:
    from agents.core.paths import data_path

    return [str(data_path("workspace")), str(data_path("outputs")), str(data_path("reports"))]


#: Review nit: the walk needs ``openat`` beneath a folder with ``O_NOFOLLOW`` (POSIX) or
#: ``NtCreateFile`` with ``RootDirectory`` and ``OBJ_DONT_REPARSE`` (Windows NTFS).
SUPPORTED = (
    (bool(getattr(os, "O_NOFOLLOW", 0)) and os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd)
    or os.name == "nt"
)


def _code_locations() -> list[Path]:
    """Folders whose files the hub or its interpreter load as code (review m1)."""
    import site
    import sys

    from agents.core.paths import data_path
    from agents.core.skills.loader import _writable_skills_dir

    places = [Path(__file__).resolve().parents[2], Path(sys.prefix), Path(sys.exec_prefix),
              Path(sys.base_prefix), data_path("skills"), _writable_skills_dir(),
              data_path("plugins"),
              data_path("hooks")]   # G17: the owner's hook definitions and their run folder
    with contextlib.suppress(Exception):      # a virtualenv without the helper
        places += [Path(p) for p in site.getsitepackages()]
    with contextlib.suppress(Exception):
        places.append(Path(site.getusersitepackages()))
    return [Path(os.path.realpath(p)) for p in places]


def _hidden_part(real: Path) -> bool:
    """A hidden component below the data root (the data root itself may be hidden)."""
    from agents.core.paths import data_root

    base = Path(os.path.realpath(data_root()))
    try:
        parts = real.relative_to(base).parts
    except ValueError:
        parts = real.parts[1:]
    return any(part.startswith(".") for part in parts)


def roots() -> list[Root]:
    """The approved folders in effect now (resolved, existing, policy-checked)."""
    from agents.core.channels import media_delivery as md

    if not SUPPORTED:
        return []

    configured = [p.strip() for p in env_str(DIRS_ENV).split(os.pathsep) if p.strip()]
    owner_listed = bool(configured)
    candidates = configured or _default_dirs()
    try:
        from agents.core.workspace import config as workspace_config

        candidates = workspace_config.hub_roots_without_workspace(DIRS_ENV, candidates)
    except Exception:  # noqa: BLE001 — no workspace module: nothing to protect from it
        logger.debug("workspace guard unavailable", exc_info=True)
    forbidden = md._forbidden_root_parents()
    inside_forbidden = md.protected_roots() + md._private_home_dirs()
    out: list[Root] = []
    for raw in candidates:
        candidate = Path(str(raw)).expanduser()
        if not candidate.is_absolute():
            logger.warning("%s: an entry is not an absolute path; ignored", DIRS_ENV)
            continue
        if candidate.is_symlink() or bool(getattr(candidate, "is_junction", lambda: False)()):
            logger.warning("%s: an entry is a link; ignored (name the folder it points to)", DIRS_ENV)
            continue
        real = md._real(candidate)
        if real is None or not real.is_dir():
            if owner_listed:
                logger.warning("%s: an entry is not an existing folder; ignored", DIRS_ENV)
            continue
        if any(real == code or md._within(real, code) or md._within(code, real) for code in _code_locations()):
            logger.warning("%s: an entry is, holds or lies in code the hub loads; ignored", DIRS_ENV)
            continue
        if _hidden_part(real):
            logger.warning("%s: an entry is inside a hidden folder; ignored", DIRS_ENV)
            continue
        if real.parent == real or any(real == bad or md._within(bad, real) for bad in forbidden):
            logger.warning("%s: an entry is or contains a protected folder; ignored", DIRS_ENV)
            continue
        if any(md._within(real, bad) for bad in inside_forbidden):
            logger.warning("%s: an entry is inside a protected or private folder; ignored", DIRS_ENV)
            continue
        if any(r.path == real for r in out):
            continue
        out.append(Root(id=_root_id(real), path=real, label=real.name or str(real)))
    return out


def standing() -> dict[str, object]:
    """What the page needs to say why no folder is shown, and how one is listed on this system."""
    return {"supported": SUPPORTED, "separator": os.pathsep,
            "listed": any(part.strip() for part in env_str(DIRS_ENV).split(os.pathsep))}


def root_for(root_id: object) -> Root:
    if isinstance(root_id, str):
        for root in roots():
            if root.id == root_id:
                return root
    raise FileBrowserError("unknown_root")


# ── walking beneath a folder ───────────────────────────────────────────────────

_DIR_FLAGS = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
              | getattr(os, "O_CLOEXEC", 0))
_FILE_FLAGS = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
               | getattr(os, "O_CLOEXEC", 0))
_NEW_FILE_FLAGS = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                   | getattr(os, "O_CLOEXEC", 0))


_NAME_ERRNOS = {errno.ENAMETOOLONG, errno.EILSEQ, errno.EINVAL}


def _lstat_at(name: str, dir_fd: int) -> os.stat_result:
    try:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        raise FileBrowserError("not_found") from None
    except OSError as exc:
        if exc.errno in _NAME_ERRNOS:
            raise FileBrowserError("bad_name") from None
        raise FileBrowserError("unreadable") from None


def _open_dir(root: Root, parts: tuple[str, ...]) -> int:
    """A directory fd for ``root/parts…``, opened component by component beneath the
    root with ``O_NOFOLLOW`` (the caller closes it)."""
    try:
        fd = os.open(root.path, _DIR_FLAGS)
    except OSError:
        raise FileBrowserError("unknown_root") from None
    try:
        for part in parts:
            st = _lstat_at(part, fd)
            if stat.S_ISLNK(st.st_mode):
                raise FileBrowserError("symlink")
            if not stat.S_ISDIR(st.st_mode):
                raise FileBrowserError("not_a_directory")
            try:
                nxt = os.open(part, _DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                raise FileBrowserError("not_found") from None
            except OSError:      # ELOOP / ENOTDIR: it became a link (or not a folder) mid-walk
                raise FileBrowserError("symlink") from None
            os.close(fd)
            fd = nxt
        return fd
    except BaseException:
        os.close(fd)
        raise


def _kind(mode: int) -> str:
    if stat.S_ISLNK(mode):
        return "link"
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISREG(mode):
        return "file"
    return "other"


def _open_file(root: Root, parts: tuple[str, ...]) -> tuple[int, Any]:
    """An fd on the regular, single-named file at ``root/parts…`` (the caller closes it)."""
    if os.name == "nt":
        from types import SimpleNamespace

        from .file_browser_windows import open_file_win

        fd, size, mtime = open_file_win(root.path, parts)
        return fd, SimpleNamespace(st_size=size, st_mtime=mtime)
    if not parts:
        raise FileBrowserError("not_a_file")
    dfd = _open_dir(root, parts[:-1])
    try:
        st = _lstat_at(parts[-1], dfd)
        if stat.S_ISLNK(st.st_mode):
            raise FileBrowserError("symlink")
        if not stat.S_ISREG(st.st_mode):
            raise FileBrowserError("not_a_file")
        try:
            fd = os.open(parts[-1], _FILE_FLAGS, dir_fd=dfd)
        except FileNotFoundError:
            raise FileBrowserError("not_found") from None
        except OSError:
            raise FileBrowserError("symlink") from None
    finally:
        os.close(dfd)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise FileBrowserError("not_a_file")
        if (fst.st_ino, fst.st_dev) != (st.st_ino, st.st_dev):
            raise FileBrowserError("symlink")
        if fst.st_nlink > 1:
            raise FileBrowserError("hard_link")
        os.set_blocking(fd, True)
        return fd, fst
    except BaseException:
        os.close(fd)
        raise


# ── reads ──────────────────────────────────────────────────────────────────────

#: A listing reads at most this many entries (shown or hidden) before it says truncated.
MAX_SCAN_ENTRIES = 5 * MAX_LIST_ENTRIES
_UPLOAD_PREFIX = ".nerva-upload-"
#: An upload's temporary file older than this was abandoned (a killed hub): removed when seen.
STALE_UPLOAD_S = 24 * 3600


def _sweep_stale_upload(entry: os.DirEntry, dir_fd: int) -> None:
    try:
        st = entry.stat(follow_symlinks=False)
        if (stat.S_ISREG(st.st_mode) and entry.name.endswith(".part")
                and time.time() - st.st_mtime > STALE_UPLOAD_S):
            os.unlink(entry.name, dir_fd=dir_fd)
    except OSError:
        logger.debug("a stale upload could not be removed", exc_info=True)


def list_dir(root_id: object, rel: object = "") -> dict:
    """The entries of a folder: dirs first, then files; denied names hidden and counted."""
    root = root_for(root_id)
    parts = split_path(rel)
    if os.name == "nt":
        from .file_browser_windows import list_dir_win

        entries, hidden, truncated = list_dir_win(
            root.path,
            parts,
            denied_fn=denied_name,
            max_scan=MAX_SCAN_ENTRIES,
            max_list=MAX_LIST_ENTRIES,
            upload_prefix=_UPLOAD_PREFIX,
            stale_upload_s=STALE_UPLOAD_S,
        )
        entries.sort(key=lambda r: (r["kind"] != "dir", r["name"].casefold()))
        return {"root": root.view(), "path": "/".join(parts), "entries": entries, "hidden": hidden,
                "truncated": truncated, "max_bytes": max_bytes()}
    fd = _open_dir(root, parts)
    entries: list[dict] = []
    hidden = 0
    seen = 0
    truncated = False
    try:
        with os.scandir(fd) as it:
            for entry in it:
                seen += 1
                if seen > MAX_SCAN_ENTRIES or len(entries) >= MAX_LIST_ENTRIES:
                    truncated = True     # review nit: never scan a huge folder to the end
                    break
                if entry.name.startswith(_UPLOAD_PREFIX):
                    _sweep_stale_upload(entry, fd)
                if denied_name(entry.name):
                    hidden += 1
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                kind = _kind(st.st_mode)
                row: dict[str, Any] = {"name": entry.name, "kind": kind, "modified": st.st_mtime}
                if kind == "file":
                    row["size"] = st.st_size
                    if st.st_nlink > 1:
                        row["hard_link"] = True
                entries.append(row)
    except OSError:
        raise FileBrowserError("unreadable") from None
    finally:
        os.close(fd)
    entries.sort(key=lambda r: (r["kind"] != "dir", r["name"].casefold()))
    return {"root": root.view(), "path": "/".join(parts), "entries": entries, "hidden": hidden,
            "truncated": truncated, "max_bytes": max_bytes()}


#: A picture, sound or video larger than this is downloaded instead of shown.
SHOW_BYTES = 50 * 1024 * 1024
_MP4_VIDEO = {b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"M4V ", b"MSNV", b"dash"}


def media_type(head: bytes) -> str | None:
    """What a browser may show of a file that starts with *head*, told by its content and never by its name.

    Only formats that carry no script: an SVG or an HTML page is text here."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF":
        return {b"WEBP": "image/webp", b"WAVE": "audio/wav"}.get(head[8:12])
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        return ("image/avif" if brand == b"avif" else "audio/mp4" if brand in {b"M4A ", b"M4B "}
                else "video/mp4" if brand in _MP4_VIDEO else None)
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm" if b"webm" in head[:64] else None
    if head.startswith(b"OggS"):
        return "audio/ogg" if any(codec in head[:128] for codec in (b"\x01vorbis", b"OpusHead", b"\x7fFLAC")) else None
    if head.startswith(b"fLaC"):
        return "audio/flac"
    # An MP3 starts with a tag, or with a frame of layer III (a UTF-16 text also starts with FF).
    if (head[:3] == b"ID3" and head[3:4] in {b"\x02", b"\x03", b"\x04"}) or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE6 == 0xE2):
        return "audio/mpeg"
    return None


def prepare_show(root_id: object, rel: object) -> tuple[Download, str]:
    """A picture, sound or video to show in the page, and its type. From the one descriptor that was checked."""
    root = root_for(root_id)
    parts = split_path(rel)
    fd, fst = _open_file(root, parts)
    try:
        head = os.read(fd, 128)
        os.lseek(fd, 0, os.SEEK_SET)
        kind = media_type(head)
        if kind is None:
            raise FileBrowserError("not_showable")
        if fst.st_size > min(SHOW_BYTES, max_bytes()):
            raise FileBrowserError("too_large_to_show")
    except OSError:
        os.close(fd)
        raise FileBrowserError("unreadable") from None
    except BaseException:
        os.close(fd)
        raise
    return Download(root, parts, fd, fst.st_size), kind


def read_preview(root_id: object, rel: object) -> dict:
    """At most :data:`PREVIEW_BYTES` of a file as text, or ``binary: true``. ``media`` is the type of a picture,
    sound or video that :func:`prepare_show` hands out."""
    root = root_for(root_id)
    parts = split_path(rel)
    fd, fst = _open_file(root, parts)
    try:
        data = os.read(fd, PREVIEW_BYTES + 1)
    except OSError:
        raise FileBrowserError("unreadable") from None
    finally:
        os.close(fd)
    truncated = len(data) > PREVIEW_BYTES
    data = data[:PREVIEW_BYTES]
    body: dict[str, Any] = {"root": root.id, "path": "/".join(parts), "size": fst.st_size,
                            "modified": fst.st_mtime, "truncated": truncated,
                            "media": media_type(data[:128]) if fst.st_size <= min(SHOW_BYTES, max_bytes()) else None}
    if b"\x00" in data or body["media"]:
        return {**body, "binary": True, "text": None}
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        if truncated and exc.start >= len(data) - 3:     # a character cut at the page end
            text = data[:exc.start].decode("utf-8", errors="replace")
        else:
            return {**body, "binary": True, "text": None}
    return {**body, "binary": False, "text": text}


class DownloadChanged(Exception):
    """The file shrank while it was sent: the stream is aborted, never padded or cut short silently."""


class Download:
    """One download. It holds the descriptor :func:`prepare_download` checked (no second
    open, so nothing can be swapped in between); :meth:`close` is idempotent and also runs
    when the object is collected, so an abandoned response never leaks it."""

    def __init__(self, root: Root, parts: tuple[str, ...], fd: int, size: int) -> None:
        import weakref

        self.root, self.parts, self.name, self.size = root, parts, parts[-1], size
        self._fd: int | None = fd
        self._finalizer = weakref.finalize(self, os.close, fd)

    def close(self) -> None:
        if self._fd is not None:
            self._fd = None
            self._finalizer()

    def chunks(self) -> Iterator[bytes]:
        """Exactly the checked size: a file that grew stops there, one that shrank aborts."""
        try:
            left = self.size
            while left > 0:
                if self._fd is None:
                    raise DownloadChanged("closed")
                block = os.read(self._fd, min(CHUNK, left))
                if not block:
                    raise DownloadChanged("the file shrank while it was sent")
                left -= len(block)
                yield block
        finally:
            self.close()


def prepare_download(root_id: object, rel: object) -> Download:
    root = root_for(root_id)
    parts = split_path(rel)
    fd, fst = _open_file(root, parts)
    if fst.st_size > max_bytes():
        os.close(fd)
        raise FileBrowserError("too_large")
    return Download(root, parts, fd, fst.st_size)


# ── a name that is taken ───────────────────────────────────────────────────────

def _found(root: Root, parts: tuple[str, ...]) -> dict | None:
    """The identity of what is at ``root/parts…`` (a link is its own entry), or None when nothing is."""
    try:
        if os.name == "nt":
            from .file_browser_windows import target_identity_win

            return {**target_identity_win(root.path, parts), "mode": 0}
        dfd, st = _target(root, parts)
        os.close(dfd)
        return {**_identity(st), "mode": st.st_mode, "links": st.st_nlink}
    except FileBrowserError as exc:
        if exc.reason == "not_found":
            return None
        raise FileBrowserError("exists" if exc.reason == "not_a_file" else exc.reason) from None


def mark_of(root: Root, path: str, found: dict) -> str:
    """A mark of one version of one file: it stands for the owner's yes to replace exactly that one."""
    seen = [root.id, path, *(str(found[key]) for key in ("ino", "dev", "size", "mtime_ns", "kind"))]
    return hashlib.sha256("\n".join(seen).encode("utf-8", "surrogatepass")).hexdigest()[:32]


def _collision(root: Root, parts: tuple[str, ...], name: str, found: dict) -> dict:
    """What the owner sees of a taken name: the file that is there, whether it can be replaced
    (only a file, and only when a trash can keep it), and a free name to keep both."""
    path = "/".join((*parts, name))
    facts: dict[str, Any] = {
        "existing": {"path": path, "kind": found["kind"], "modified": found["mtime_ns"] / 1e9,
                     "mark": mark_of(root, path, found),
                     **({"size": found["size"]} if found["kind"] == "file" else {})},
        "can_replace": found["kind"] == "file", "free_name": free_name(root, parts, name)}
    if facts["can_replace"]:
        because = os_trash.refusal(root.path.joinpath(*parts), name)
        if because:
            facts.update(can_replace=False, because=because)
    return facts


def free_name(root: Root, parts: tuple[str, ...], name: str) -> str:
    """*name*, or ``name (2).ext`` and so on: the first that nothing has in that folder."""
    stem, dot, suffix = name.rpartition(".")
    if not stem:
        stem, dot, suffix = name, "", ""
    candidate = name
    for number in range(2, 1000):
        if _found(root, (*parts, candidate)) is None:
            return candidate
        tail = f" ({number}){dot}{suffix}"
        head = stem
        while head and len((head + tail).encode("utf-8", "surrogatepass")) > MAX_NAME_CHARS:
            head = head[:-1]
        candidate = _check_write_name(head + tail)
    raise FileBrowserError("exists")


def _to_trash(root: Root, parts: tuple[str, ...], expected: dict) -> os_trash.Trashed:
    """Put this very file (or folder) in the trash, or refuse with nothing changed."""
    folder, name = root.path.joinpath(*parts[:-1]), parts[-1]
    try:
        if os.name == "nt":
            from .file_browser_windows import target_identity_win

            if not _same_identity(target_identity_win(root.path, parts), expected):
                raise FileBrowserError("changed_since_request")
            return os_trash.trash(folder, name)
        dfd, st = _target(root, parts)
        try:
            if not _same(st, expected):
                raise FileBrowserError("changed_since_request")
            return os_trash.trash(folder, name, dir_fd=dfd)
        finally:
            os.close(dfd)
    except os_trash.TrashUnavailable as exc:
        raise FileBrowserError("no_trash", because=str(exc)) from None
    except FileBrowserError as exc:
        raise FileBrowserError("changed_since_request" if exc.reason == "not_found" else exc.reason, **exc.facts) from None


# ── writes that replace nothing by themselves ──────────────────────────────────

def make_dir(root_id: object, rel_dir: object, name: object) -> dict:
    root = root_for(root_id)
    parts = split_path(rel_dir)
    name = _check_write_name(name)
    if os.name == "nt":
        from .file_browser_windows import make_dir_win

        make_dir_win(root.path, parts, name)
        return {"root": root.id, "path": "/".join((*parts, name)), "kind": "dir"}
    dfd = _open_dir(root, parts)
    try:
        os.mkdir(name, 0o700, dir_fd=dfd)
    except FileExistsError:
        raise FileBrowserError("exists") from None
    except OSError:
        raise FileBrowserError("unwritable") from None
    finally:
        os.close(dfd)
    return {"root": root.id, "path": "/".join((*parts, name)), "kind": "dir"}


class Upload:
    """One upload: a hidden temporary file in the target folder, linked into place by
    :meth:`commit` without replacing anything. Always :meth:`close` it.

    ``replaces`` is the mark of the file the owner agreed to replace (:func:`mark_of`); that file
    goes to the trash when the whole upload is here. ``keep_both`` takes the next free name."""

    def __init__(self, root_id: object, rel_dir: object, name: object, *, limit: int | None = None,
                 replaces: str | None = None, keep_both: bool = False):
        self.root = root_for(root_id)
        self.parts = split_path(rel_dir)
        self.name = _check_write_name(name)
        self.limit = max_bytes() if limit is None else int(limit)
        self.size = 0
        self.kept: str | None = None        # where the replaced file is now
        self._replaces: dict | None = None
        self._mode: int | None = None       # the permissions it gets; none: only this account's
        there = _found(self.root, (*self.parts, self.name))
        if there is not None and keep_both:
            self.name = free_name(self.root, self.parts, self.name)
        elif there is not None:
            facts = _collision(self.root, self.parts, self.name, there)
            if replaces is None:
                raise FileBrowserError("exists", **facts)
            if not facts["can_replace"]:
                raise FileBrowserError("no_trash" if facts.get("because") else "exists", **facts)
            if replaces != facts["existing"]["mark"]:
                raise FileBrowserError("changed_since_request", **facts)
            self._replaces, self._mode = there, there["mode"] & 0o777
        self._win = None
        if os.name == "nt":
            from .file_browser_windows import WinUploadBackend

            self._win = WinUploadBackend(self.root.path, self.parts, self.name, _UPLOAD_PREFIX,
                                         replaces=self._replaces is not None)
            self._dfd = None
            self._fd = None
            self._tmp = ""
            self._linked = False
            return
        self._tmp = f"{_UPLOAD_PREFIX}{uuid.uuid4().hex}.part"
        self._dfd = _open_dir(self.root, self.parts)
        try:
            if self._replaces is None and self._exists(self.name):
                raise FileBrowserError("exists")
            self._fd: int | None = os.open(self._tmp, _NEW_FILE_FLAGS, 0o600, dir_fd=self._dfd)
        except FileBrowserError:
            os.close(self._dfd)
            raise
        except OSError:
            os.close(self._dfd)
            raise FileBrowserError("unwritable") from None
        self._linked = False

    def _exists(self, name: str) -> bool:
        try:
            os.stat(name, dir_fd=self._dfd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            return False

    def write(self, data: bytes) -> None:
        if self._win is not None:
            self.size += len(data)
            if self.size > self.limit:
                raise FileBrowserError("too_large")
            self._win.write(data)
            return
        if self._fd is None:
            raise FileBrowserError("unwritable")
        self.size += len(data)
        if self.size > self.limit:
            raise FileBrowserError("too_large")
        view = memoryview(data)
        try:
            while view:
                written = os.write(self._fd, view)
                view = view[written:]
        except OSError:
            raise FileBrowserError("unwritable") from None

    def keep_dates(self, fst: Any) -> None:
        """Give the new file the modification time and the permissions of the file it is a copy of."""
        if self._fd is not None and os.utime in os.supports_fd:
            self._mode = fst.st_mode & 0o777
            with contextlib.suppress(OSError):
                os.utime(self._fd, ns=(fst.st_mtime_ns, fst.st_mtime_ns))

    def commit(self) -> dict:
        """Publish it. A file that is replaced goes to the trash first, and comes back when this fails."""
        if self._win is not None:
            self._win.flush()
        else:
            self._flush()
        if self._replaces is None:
            return self._publish()
        with _replacing:
            return self._replace(self._replaces)

    def _replace(self, old: dict) -> dict:
        trashed = _to_trash(self.root, (*self.parts, self.name), old)
        self.kept = trashed.where
        try:
            return {**self._publish(), "replaced_kept_in": self.kept}
        except FileBrowserError as exc:
            if not trashed.put_back():
                raise FileBrowserError(exc.reason, replaced_kept_in=trashed.where) from None
            self.kept = None
            raise

    def _flush(self) -> None:
        if self._fd is None:
            raise FileBrowserError("unwritable")
        try:
            if self._mode is not None and os.chmod in os.supports_fd:
                os.chmod(self._fd, self._mode)
            os.fsync(self._fd)
        except OSError:
            raise FileBrowserError("unwritable") from None
        os.close(self._fd)
        self._fd = None

    def _publish(self) -> dict:
        if self._win is not None:
            self._win.commit()
            self._linked = True
            return {"root": self.root.id, "path": "/".join((*self.parts, self.name)), "kind": "file",
                    "size": self.size}
        try:
            os.link(self._tmp, self.name, src_dir_fd=self._dfd, dst_dir_fd=self._dfd,
                    follow_symlinks=False)
        except FileExistsError:
            raise FileBrowserError("exists") from None
        except OSError as exc:
            if exc.errno not in {errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EXDEV, errno.EMLINK}:
                raise FileBrowserError("unwritable") from None
            # A filesystem without hard links: check, then rename (a narrow race only
            # against the owner's own writes in this folder).
            if self._exists(self.name):
                raise FileBrowserError("exists") from None
            try:
                os.rename(self._tmp, self.name, src_dir_fd=self._dfd, dst_dir_fd=self._dfd)
            except OSError:
                raise FileBrowserError("unwritable") from None
        self._linked = True
        return {"root": self.root.id, "path": "/".join((*self.parts, self.name)), "kind": "file",
                "size": self.size}

    def close(self) -> None:
        if self._win is not None:
            self._win.close()
            self._win = None
            return
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        if self._dfd is not None:
            try:
                os.unlink(self._tmp, dir_fd=self._dfd)
            except FileNotFoundError:
                pass
            except OSError:
                logger.warning("an upload's temporary file could not be removed")
            os.close(self._dfd)
            self._dfd = None


# ── rename / move / delete: an approval card, applied from a human's accept ────

def card_id(value: Any) -> Any:
    """An inode or volume number as a card carries it: text above 63 bits (a Windows volume
    serial, a network share's inode), which a signed card cannot hold as a number."""
    return str(value) if isinstance(value, int) and value >= 1 << 63 else value


def _identity(st: os.stat_result) -> dict:
    return {"ino": card_id(st.st_ino), "dev": card_id(st.st_dev), "size": st.st_size, "mtime_ns": st.st_mtime_ns,
            "kind": _kind(st.st_mode)}


def _target(root: Root, parts: tuple[str, ...]) -> tuple[int, os.stat_result]:
    """The parent folder's fd and the target's lstat (a link is its own entry)."""
    if not parts:
        raise FileBrowserError("bad_path")
    dfd = _open_dir(root, parts[:-1])
    try:
        return dfd, _lstat_at(parts[-1], dfd)
    except BaseException:
        os.close(dfd)
        raise


def _dir_empty(dfd: int, name: str) -> bool:
    fd = os.open(name, _DIR_FLAGS, dir_fd=dfd)
    try:
        with os.scandir(fd) as it:
            return next(iter(it), None) is None
    finally:
        os.close(fd)


def _human_size(size: int) -> str:
    step = 1024.0
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < step or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= step
    return f"{size} B"  # pragma: no cover


def delete_request(root_id: object, rel: object) -> dict:
    """``{title, payload, preview}`` for a ``files.delete`` card (nothing is deleted)."""
    root = root_for(root_id)
    parts = split_path(rel)
    if os.name == "nt":
        from .file_browser_windows import target_identity_win

        target_id = target_identity_win(root.path, parts, check_empty_dir=True)
        kind = target_id["kind"]
        path = "/".join(parts)
        what = {"file": "file", "dir": "empty folder", "link": "link"}[kind]
        preview = {"action": f"Delete the {what}", "folder": root.label, "folder_path": str(root.path),
                   "path": path, "kind": kind, "irreversible": True}
        if kind == "file":
            preview["size"] = _human_size(target_id["size"])
        payload = {"op": "delete", "root_id": root.id, "root_path": str(root.path), "path": path,
                   "target": target_id}
        return {"title": f"Delete {path} in {root.label}", "payload": payload, "preview": preview}
    dfd, st = _target(root, parts)
    try:
        kind = _kind(st.st_mode)
        if kind == "other":
            raise FileBrowserError("not_a_file")
        if kind == "dir" and not _dir_empty(dfd, parts[-1]):
            raise FileBrowserError("not_empty")
    except OSError:
        raise FileBrowserError("unreadable") from None
    finally:
        os.close(dfd)
    path = "/".join(parts)
    what = {"file": "file", "dir": "empty folder", "link": "link"}[kind]
    preview = {"action": f"Delete the {what}", "folder": root.label, "folder_path": str(root.path),
               "path": path, "kind": kind, "irreversible": True}
    if kind == "file":
        preview["size"] = _human_size(st.st_size)
    payload = {"op": "delete", "root_id": root.id, "root_path": str(root.path), "path": path,
               "target": _identity(st)}
    return {"title": f"Delete {path} in {root.label}", "payload": payload, "preview": preview}


def rename_request(root_id: object, rel: object, new_name: object) -> dict:
    """``{title, payload, preview}`` for a ``files.rename`` card within the same folder."""
    root = root_for(root_id)
    parts = split_path(rel)
    new_name = _check_write_name(new_name)
    if parts and new_name == parts[-1]:
        raise FileBrowserError("exists")
    if os.name == "nt":
        from .file_browser_windows import check_not_exists_in_parent_win

        target_id = check_not_exists_in_parent_win(root.path, parts, new_name)
        path = "/".join(parts)
        new_path = "/".join((*parts[:-1], new_name))
        preview = {"action": "Rename", "folder": root.label, "folder_path": str(root.path),
                   "path": path, "new_path": new_path, "kind": target_id["kind"], "irreversible": True}
        payload = {"op": "rename", "root_id": root.id, "root_path": str(root.path), "path": path,
                   "new_name": new_name, "target": target_id}
        return {"title": f"Rename {path} to {new_name} in {root.label}", "payload": payload,
                "preview": preview}
    dfd, st = _target(root, parts)
    try:
        if _kind(st.st_mode) == "other":
            raise FileBrowserError("not_a_file")
        try:
            os.stat(new_name, dir_fd=dfd, follow_symlinks=False)
            raise FileBrowserError("exists")
        except FileNotFoundError:
            pass
    finally:
        os.close(dfd)
    path = "/".join(parts)
    new_path = "/".join((*parts[:-1], new_name))
    preview = {"action": "Rename", "folder": root.label, "folder_path": str(root.path),
               "path": path, "new_path": new_path, "kind": _kind(st.st_mode), "irreversible": True}
    payload = {"op": "rename", "root_id": root.id, "root_path": str(root.path), "path": path,
               "new_name": new_name, "target": _identity(st)}
    return {"title": f"Rename {path} to {new_name} in {root.label}", "payload": payload,
            "preview": preview}


def _when(mtime_ns: int) -> str:
    from agents.core import owner_clock

    return owner_clock.shown(mtime_ns / 1e9)


def _pinned(found: dict) -> dict:
    return {key: found[key] for key in ("ino", "dev", "size", "mtime_ns", "kind")}


def _movable(root: Root, parts: tuple[str, ...]) -> dict:
    """The identity of a file or folder that may move. A link would point elsewhere from its new
    place, and what has other names (hard links) may be a protected file: neither moves."""
    if not parts:
        raise FileBrowserError("bad_path")
    found = _found(root, parts)
    if found is None:
        raise FileBrowserError("not_found")
    if found["kind"] == "link":
        raise FileBrowserError("symlink")
    if found["kind"] == "file":
        if os.name == "nt":
            os.close(_open_file(root, parts)[0])        # it refuses a hard link
        elif found["links"] > 1:
            raise FileBrowserError("hard_link")
    elif found["kind"] != "dir":
        raise FileBrowserError("not_a_file")
    return found


def _folder_identity(root: Root, parts: tuple[str, ...]) -> dict:
    """The identity of a folder; ``()`` is the approved folder itself."""
    if os.name == "nt":
        from .file_browser_windows import folder_identity_win

        return folder_identity_win(root.path, parts)
    fd = _open_dir(root, parts)
    try:
        return _identity(os.fstat(fd))
    finally:
        os.close(fd)


def move_request(root_id: object, rel: object, dest_root_id: object, dest_rel: object,
                 on_conflict: str = "ask") -> dict:
    """``{title, payload, preview}`` for a ``files.move`` card to another folder (nothing moves).

    A taken name is refused with what is there (*on_conflict* ``ask``), or the card names a free
    name (``keep_both``) or the very file that goes to the trash for it (``replace``)."""
    root, dest = root_for(root_id), root_for(dest_root_id)
    parts, dest_parts = split_path(rel), split_path(dest_rel)
    source = _movable(root, parts)
    name = _check_write_name(parts[-1])
    folder = _folder_identity(dest, dest_parts)
    home = _folder_identity(root, parts[:-1])
    if (folder["ino"], folder["dev"]) == (home["ino"], home["dev"]):
        raise FileBrowserError("same_place")
    here = root.path.joinpath(*parts)
    there = dest.path.joinpath(*dest_parts)
    if source["kind"] == "dir" and (there == here or here in there.parents):
        raise FileBrowserError("into_itself")
    other_disk = folder["dev"] != source["dev"]
    if other_disk and source["kind"] == "dir":
        raise FileBrowserError("other_disk")
    replaces = None
    found = _found(dest, (*dest_parts, name))
    if found is not None:
        facts = _collision(dest, dest_parts, name, found)
        if source["kind"] != "file":
            facts["can_replace"] = False
        if on_conflict == "keep_both":
            name = facts["free_name"]
        elif on_conflict != "replace":
            raise FileBrowserError("exists", **facts)
        elif not facts["can_replace"]:
            raise FileBrowserError("no_trash" if facts.get("because") else "exists", **facts)
        else:
            replaces = _pinned(found)
    path, new_path = "/".join(parts), "/".join((*dest_parts, name))
    place = f"{dest.label}/{new_path}"
    title = f"Move {path} from {root.label} to {place}"
    preview = {"action": "Move the file" if source["kind"] == "file" else "Move the folder and everything in it",
               "folder": root.label, "folder_path": str(root.path), "path": path, "kind": source["kind"],
               "to_folder": dest.label, "to_folder_path": str(dest.path), "new_path": new_path, "irreversible": True}
    if source["kind"] == "file":
        preview["size"] = _human_size(source["size"])
    if other_disk:
        preview["other_disk"] = "It is copied there first, and removed here when the copy is whole."
    if replaces:
        size = _human_size(replaces["size"])
        title = (f"Replace {place} ({size}, changed {_when(replaces['mtime_ns'])}; it goes to the trash) "
                 f"with {path} from {root.label}")
        preview["replaces"] = f"{place} · {size} · changed {_when(replaces['mtime_ns'])}. It goes to the trash."
    payload = {"op": "move", "root_id": root.id, "root_path": str(root.path), "path": path, "target": place,
               "source": _pinned(source), "dest_root_id": dest.id, "dest_root_path": str(dest.path),
               "dest_path": "/".join(dest_parts), "new_name": name, "replaces": replaces}
    return {"title": title, "payload": payload, "preview": preview}


def _apply_move(payload: dict) -> dict:
    """Move what the card names, as it was on the card, or refuse with both ends as they were."""
    root, dest = root_for(payload.get("root_id")), root_for(payload.get("dest_root_id"))
    if str(root.path) != payload.get("root_path") or str(dest.path) != payload.get("dest_root_path"):
        return _refused("root_changed")
    parts, dest_parts = split_path(payload.get("path")), split_path(payload.get("dest_path"))
    name = _check_write_name(payload.get("new_name"))
    replaces = payload.get("replaces")
    if replaces is not None and (not isinstance(replaces, dict) or payload["source"].get("kind") != "file"):
        return _refused("payload_invalid")
    source = _movable(root, parts)
    if not _same_identity(source, payload["source"]):
        return _refused("changed_since_request")
    here, there = root.path.joinpath(*parts), dest.path.joinpath(*dest_parts)
    if here == there or here in there.parents:
        return _refused("into_itself")
    found = _found(dest, (*dest_parts, name))
    if replaces is None and found is not None:
        return _refused("exists")
    if replaces is not None and (found is None or not _same_identity(found, replaces)):
        return _refused("changed_since_request")
    done = {"status": "ok", "kind": KIND_MOVE, "moved": "/".join(parts),
            "to": f"{dest.label}/{'/'.join((*dest_parts, name))}"}
    if _folder_identity(dest, dest_parts)["dev"] != source["dev"]:
        return _move_to_other_disk(root, parts, dest, dest_parts, name, source, replaces, done)
    with _replacing if replaces is not None else contextlib.nullcontext():
        return _move_here(root, parts, dest, dest_parts, name, source, replaces, done)


def _move_here(root: Root, parts: tuple[str, ...], dest: Root, dest_parts: tuple[str, ...], name: str,
               source: dict, replaces: dict | None, done: dict) -> dict:
    """Rename it into the other folder of the same disk; a file it replaces goes to the trash first."""
    trashed = _to_trash(dest, (*dest_parts, name), replaces) if replaces is not None else None
    try:
        if os.name == "nt":
            from .file_browser_windows import move_win

            move_win(root.path, parts, dest.path, dest_parts, name, source)
        else:
            _move_posix(root, parts, dest, dest_parts, name, source)
    except (FileBrowserError, OSError) as exc:
        lost = trashed is not None and not trashed.put_back()
        if getattr(exc, "errno", None) == errno.EXDEV and not lost:     # one disk, mounted twice
            return _move_to_other_disk(root, parts, dest, dest_parts, name, source, replaces, done)
        reason = exc.reason if isinstance(exc, FileBrowserError) else "unwritable"
        logger.warning("an approved move could not be applied (%s)", reason)
        return {**_refused(reason), **({"replaced_kept_in": trashed.where} if lost and trashed else {})}
    return {**done, **({"replaced_kept_in": trashed.where} if trashed else {})}


def _move_posix(root: Root, parts: tuple[str, ...], dest: Root, dest_parts: tuple[str, ...], name: str,
                source: dict) -> None:
    sfd, st = _target(root, parts)
    try:
        dfd = _open_dir(dest, dest_parts)
        try:
            if not _same(st, source):
                raise FileBrowserError("changed_since_request")
            _rename_no_replace(sfd, parts[-1], dfd, name, st)
        finally:
            os.close(dfd)
    finally:
        os.close(sfd)


def _move_to_other_disk(root: Root, parts: tuple[str, ...], dest: Root, dest_parts: tuple[str, ...], name: str,
                        source: dict, replaces: dict | None, done: dict) -> dict:
    """Copy the whole file there, publish it, and only then remove the original."""
    if source["kind"] != "file":
        return _refused("other_disk")
    fd, fst = _open_file(root, parts)
    try:
        mark = mark_of(dest, "/".join((*dest_parts, name)), replaces) if replaces is not None else None
        copy = Upload(dest.id, "/".join(dest_parts), name, limit=MAX_MOVE_BYTES, replaces=mark)
        try:
            while copy.size <= source["size"] and (block := os.read(fd, 1024 * 1024)):
                copy.write(block)
            if copy.size != source["size"] or not _same_identity(_movable(root, parts), source):
                return _refused("changed_since_request")
            copy.keep_dates(fst)
            made = copy.commit()
        finally:
            copy.close()
    except OSError:
        return _refused("unreadable")
    finally:
        os.close(fd)
    if os.name == "nt":
        with contextlib.suppress(OSError):      # its handle cannot take the date before it is published
            os.utime(dest.path.joinpath(*dest_parts, name), (fst.st_mtime, fst.st_mtime))
    kept = {"replaced_kept_in": copy.kept} if copy.kept else {}
    gone = apply_payload({"op": "delete", "root_id": root.id, "root_path": str(root.path), "path": "/".join(parts),
                          "target": source}, kind=KIND_DELETE)
    if gone.get("status") != "ok":
        return {"status": "failed", "reason": "source_left", "copied_to": made["path"], **kept}
    return {**done, **kept}


def shown_path(root_id: object, rel: object) -> Path:
    """The full path of a file or folder that the browser shows, walked and checked now; the approved
    folder itself for ``""``. For the file manager of the hub's own computer."""
    root, parts = root_for(root_id), split_path(rel)
    if parts:
        found = _found(root, parts)
        if found is None:
            raise FileBrowserError("not_found")
        if found["kind"] not in {"file", "dir"}:
            raise FileBrowserError("symlink" if found["kind"] == "link" else "not_a_file")
    return root.path.joinpath(*parts)


#: The size of a folder on a trash card is counted up to this many files.
MAX_COUNTED = 20_000


def _holds(folder: Path) -> str:
    """How much a folder holds, for its card: names that the browser hides are counted and said."""
    files = hidden = size = 0
    for base, folders, names in os.walk(folder):
        hidden += sum(denied_name(name) for name in (*folders, *names))
        for name in names:
            files += 1
            with contextlib.suppress(OSError):
                size += os.lstat(os.path.join(base, name)).st_size
        if files > MAX_COUNTED:
            return f"more than {MAX_COUNTED} files"
    said = f"{files} file{'' if files == 1 else 's'}, {_human_size(size)}"
    return f"{said}, {hidden} of the names in it hidden on the Files page" if hidden else said


def trash_request(root_id: object, rel: object) -> dict:
    """``{title, payload, preview}`` for a ``files.trash`` card (nothing moves yet)."""
    root, parts = root_for(root_id), split_path(rel)
    if not parts:
        raise FileBrowserError("bad_path")
    here, found = shown_path(root_id, rel), _found(root, parts)
    if found is None:
        raise FileBrowserError("not_found")
    because = os_trash.refusal(here.parent, parts[-1])
    if because:
        raise FileBrowserError("no_trash", because=because)
    path, folder = "/".join(parts), found["kind"] == "dir"
    holds = _holds(here) if folder else _human_size(found["size"])
    what = f"the folder {path} with everything in it ({holds})" if folder else path
    preview = {"action": f"Move the {'folder and everything in it' if folder else 'file'} to the trash of the computer",
               "folder": root.label, "folder_path": str(root.path), "path": path, "kind": found["kind"], "size": holds,
               "undo": "It can be put back from the trash until the trash is emptied."}
    payload = {"op": "trash", "root_id": root.id, "root_path": str(root.path), "path": path,
               "target": "the trash of the computer", "source": _pinned(found)}
    return {"title": f"Move {what} from {root.label} to the trash", "payload": payload, "preview": preview}


def _apply_trash(payload: dict) -> dict:
    root = root_for(payload.get("root_id"))
    if str(root.path) != payload.get("root_path"):
        return _refused("root_changed")
    parts = split_path(payload.get("path"))
    if not parts or payload["source"].get("kind") not in {"file", "dir"}:
        return _refused("payload_invalid")
    trashed = _to_trash(root, parts, payload["source"])
    return {"status": "ok", "kind": KIND_TRASH, "trashed": "/".join(parts), "kept_in": trashed.where}


def _refused(reason: str) -> dict:
    return {"status": "refused", "reason": reason}


def _same(st: os.stat_result, target: dict) -> bool:
    return _same_identity(_identity(st), target)


def _same_identity(now: dict, target: dict) -> bool:
    keys = ("ino", "dev", "kind", "mtime_ns") + (("size",) if now["kind"] == "file" else ())
    return all(card_id(now[k]) == card_id(target.get(k)) for k in keys)


def _rename_no_replace(sfd: int, name: str, dfd: int, new_name: str, st: os.stat_result) -> None:
    """Give *name* of the folder *sfd* the name *new_name* in the folder *dfd*; ``exists`` when it is taken."""
    try:
        os.stat(new_name, dir_fd=dfd, follow_symlinks=False)
        raise FileBrowserError("exists")
    except FileNotFoundError:
        pass
    if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
        # No-replace for a file: a second name, then drop the first.
        try:
            os.link(name, new_name, src_dir_fd=sfd, dst_dir_fd=dfd, follow_symlinks=False)
        except FileExistsError:
            raise FileBrowserError("exists") from None
        except OSError:
            os.rename(name, new_name, src_dir_fd=sfd, dst_dir_fd=dfd)
        else:
            try:
                os.unlink(name, dir_fd=sfd)
            except OSError:
                # A folder this account may only read keeps the old name: the new one goes again.
                with contextlib.suppress(OSError):
                    if os.stat(new_name, dir_fd=dfd, follow_symlinks=False).st_ino == st.st_ino:
                        os.unlink(new_name, dir_fd=dfd)
                raise
    else:
        # A folder (or a link) has no link-based no-replace: the absence of the new name
        # was checked inside this same directory fd just above; the residual race is only
        # against a write in this folder between that check and the rename. Python has
        # no renameat2(RENAME_NOREPLACE) binding, which would close it.
        os.rename(name, new_name, src_dir_fd=sfd, dst_dir_fd=dfd)


def apply_payload(payload: object, *, kind: str) -> dict:
    """Apply an accepted card's payload after re-walking it (sync; see apply_approved)."""
    if not isinstance(payload, dict):
        return _refused("payload_invalid")
    op = payload.get("op")
    apply = {(KIND_MOVE, "move"): _apply_move, (KIND_TRASH, "trash"): _apply_trash}.get((kind, str(op)))
    if apply is not None and isinstance(payload.get("source"), dict):
        try:
            return apply(payload)
        except FileBrowserError as exc:
            reason = {"unknown_root": "root_changed", "not_found": "changed_since_request"}.get(exc.reason, exc.reason)
            return {**_refused(reason), **{k: v for k, v in exc.facts.items() if k == "replaced_kept_in"}}
    if not isinstance(payload.get("target"), dict):
        return _refused("payload_invalid")
    if (kind, op) not in {(KIND_DELETE, "delete"), (KIND_RENAME, "rename")}:
        return _refused("payload_invalid")
    try:
        root = root_for(payload.get("root_id"))
        if str(root.path) != payload.get("root_path"):
            return _refused("root_changed")
        parts = split_path(payload.get("path"))
        new_name = _check_write_name(payload.get("new_name")) if op == "rename" else None
        if os.name == "nt":
            from .file_browser_windows import apply_payload_win

            return apply_payload_win(
                root.path,
                parts,
                op=op,
                kind=kind,
                expected_target=payload["target"],
                new_name=new_name,
            )
        dfd, st = _target(root, parts)
    except FileBrowserError as exc:
        return _refused("root_changed" if exc.reason == "unknown_root" else exc.reason)
    try:
        if not _same(st, payload["target"]):
            return _refused("changed_since_request")
        name = parts[-1]
        if op == "delete":
            if stat.S_ISDIR(st.st_mode):
                os.rmdir(name, dir_fd=dfd)
            else:
                os.unlink(name, dir_fd=dfd)
            return {"status": "ok", "kind": kind, "deleted": "/".join(parts)}
        _rename_no_replace(dfd, name, dfd, new_name, st)
        return {"status": "ok", "kind": kind, "renamed": "/".join(parts),
                "to": "/".join((*parts[:-1], new_name))}
    except FileBrowserError as exc:
        return _refused(exc.reason)
    except OSError as exc:
        if exc.errno in {errno.ENOTEMPTY, errno.EEXIST}:
            return _refused("not_empty" if op == "delete" else "exists")
        if isinstance(exc, FileNotFoundError):
            return _refused("changed_since_request")
        logger.warning("an approved %s could not be applied (%s)", kind, type(exc).__name__)
        return {"status": "failed", "reason": "apply_failed"}
    finally:
        os.close(dfd)


async def apply_approved(task: Any, orch: Any) -> dict:
    """Apply a ``files.delete`` / ``rename`` / ``move`` / ``trash`` task a human accepted
    (``irreversible.execute`` checked who decided), then audit it."""
    kind = str(getattr(task, "kind", "") or "")
    result = await asyncio.to_thread(apply_payload, getattr(task, "payload", None), kind=kind)
    payload = getattr(task, "payload", None) or {}
    await audit(orch, f"{kind} task {getattr(task, 'id', None)} by {getattr(task, 'decided_by', '')}: "
                      f"{result.get('status')} {result.get('reason', '')} "
                      f"{payload.get('path', '') if isinstance(payload, dict) else ''}".strip(),
                "file_browser_" + kind.removeprefix("files."))
    return result


async def audit(orch: Any, preview: str, action: str) -> None:
    """One audit row (never file contents); a missing or failing audit log is logged."""
    audit_log = getattr(orch, "audit", None) if orch is not None else None
    if audit_log is None:
        return
    from agents.core.security.types import SecurityEvent, SecurityEventType

    try:
        await asyncio.to_thread(audit_log.log, SecurityEvent(
            event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(),
            content_preview=preview[:500], action_taken=action))
    except Exception:  # noqa: BLE001
        logger.warning("a file browser audit row could not be written (%s)", action)


__all__ = ["APPROVAL_KINDS", "DIRS_ENV", "Download", "FileBrowserError", "KIND_DELETE", "KIND_MOVE", "KIND_RENAME", "KIND_TRASH",
           "MAX_BYTES_ENV", "REASONS", "Root", "Upload", "apply_approved", "apply_payload", "audit",
           "delete_request", "denied_name", "free_name", "list_dir", "make_dir", "mark_of", "max_bytes", "move_request", "prepare_download",
           "read_preview", "rename_request", "root_for", "roots", "shown_path", "split_path", "trash_request"]
