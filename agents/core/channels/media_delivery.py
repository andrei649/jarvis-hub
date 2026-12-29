"""media_delivery.py — which local files may leave in a chat reply, and how (H070, G16).

A reply can name a file the turn produced with a line of its own::

    MEDIA: /path/to/the/file.png

The line is taken out of the words and the file is attached after them. A file in one of the
hub's own output folders may be named without its full path (:data:`HUB_FOLDERS`,
``MEDIA: outputs/chart.png``), so the model is told how to attach a file
(:func:`guidance`) without being told where on this machine the hub keeps its data. A channel
that carries no files says so in place of the line (:func:`unattached`). Which files may
leave is an exfiltration policy, not a convenience, so every rule here refuses by default:

* **Approved output directories only.** A file is deliverable only when it lies under one
  of the delivery roots: the hub's own output folders (``<data>/outputs``,
  ``<data>/workspace/outputs``, ``<data>/media/generated``, ``<data>/reports``) that exist,
  plus any directory the owner
  lists in ``JARVIS_MEDIA_DELIVERY_DIRS`` (``os.pathsep``-separated, absolute, existing).
  A listed directory that is, or contains, a protected place (the filesystem root, the
  home directory, the data root, its ``security``/``tokens``/``vault`` folders, the code
  checkout) or lies inside a private home folder (``~/.ssh``, ``~/.gnupg``, ``~/.config`` …)
  is ignored and named in the log; it can never widen the policy that far.
* **No escape.** The path must be absolute. ``..`` is refused before anything is
  resolved, the fully resolved path must still be under a resolved root (a symlink inside
  a root that points out of it is refused), the final component may not be a symlink at
  all. The file is then opened one component at a time from the root, each with
  ``O_NOFOLLOW`` relative to the folder opened before it, so a folder swapped for a link
  between the check and the open fails the walk; the opened file must be the very file
  that was checked (inode and device), and a file with more than one name (a hard link,
  which could carry a protected file into an approved folder) is refused.
* **Never secrets, config or data stores.** A hidden component (``.ssh``, ``.env``), a
  name that looks like a credential or a key (``*.pem``, ``*.key``, ``id_rsa``,
  ``secrets*``, ``credentials*``, ``*token*``), a database or settings file (``*.db``,
  ``*.sqlite``, ``*.enc``, ``*.json`` config in a protected tree) or anything under the
  protected folders above is refused even inside an approved root.
* **Regular files of bounded size.** The path must be a regular file before anything is
  opened (a FIFO or device would block), and it is opened non-blocking and checked again;
  the adapter also bounds the whole check in time. ``JARVIS_MEDIA_DELIVERY_MAX_BYTES``
  (20 MiB by default, never above 50 MiB — Telegram's bot upload limit); an empty file is
  refused.
* **Directives.** Only a ``MEDIA:`` line of its own, outside a fenced code block, counts;
  while a reply streams, those lines are held back (:func:`strip_partial`; on the pages and
  the terminal, which are sent only what is new, :class:`DirectiveFilter`).
* **At most** :data:`MAX_FILES_PER_REPLY` files per reply.

A refusal is a short reason (``outside_allowed_dirs``, ``symlink``, ``too_large`` …) that
the chat is told as one line; the path itself is never echoed back into the chat or the
log. Who may receive a file, and the kernel crossing, are the adapter's call
(``telegram.py``: only the owner, inside the turn that produced it; ``outbound_files.py``: a
file a script named, to the owner's private chat).
"""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from ..env_config import env_int, env_str

logger = logging.getLogger("jarvis.channels.media_delivery")

DIRS_ENV = "JARVIS_MEDIA_DELIVERY_DIRS"
MAX_BYTES_ENV = "JARVIS_MEDIA_DELIVERY_MAX_BYTES"
DEFAULT_MAX_BYTES = 20 * 1024 * 1024
MAX_BYTES_CEILING = 50 * 1024 * 1024        # Telegram's (catalog: max_upload_bytes)
MAX_FILES_PER_REPLY = 4
#: A directive line: ``MEDIA:`` then a path, alone on its line (leading spaces allowed).
_DIRECTIVE = re.compile(r"^[ \t]*MEDIA:[ \t]*(?P<path>\S(?:[^\r\n]*\S)?)[ \t]*$")
_MAX_PATH = 1024

#: Names that are never sent, wherever they are (lower-cased match on the file name).
_SECRET_NAME = re.compile(
    r"(^id_(rsa|dsa|ecdsa|ed25519)|\.(pem|key|p12|pfx|kdbx|enc|db|sqlite3?|db-wal|db-shm|"
    r"keystore|jks|gpg|asc)$|^(secrets?|credentials?|\.?env)([._-]|$)|token|passw|"
    r"private[_-]?key|\.netrc$|authorized_keys|known_hosts)")

REASON_NOT_ABSOLUTE = "not_absolute"
REASON_TRAVERSAL = "path_traversal"
REASON_OUTSIDE = "outside_allowed_dirs"
REASON_SYMLINK = "symlink"
REASON_PROTECTED = "protected_location"
REASON_SECRET_NAME = "secret_like_name"  # nosec B105 — a refusal reason, not a credential
REASON_NOT_FILE = "not_a_regular_file"
REASON_MISSING = "not_found"
REASON_TOO_LARGE = "too_large"
REASON_EMPTY = "empty"
REASON_UNREADABLE = "unreadable"
REASON_TOO_MANY = "too_many_files"
REASON_HARDLINK = "hard_link"
REASON_TIMEOUT = "timed_out"

#: What the chat is told for each refusal (never the path).
REFUSAL_TEXT = {
    REASON_NOT_ABSOLUTE: "the path is not absolute",
    REASON_TRAVERSAL: "the path climbs out with '..'",
    REASON_OUTSIDE: "it is not in a folder Nerva may send from",
    REASON_SYMLINK: "it is a link, and links are never followed",
    REASON_PROTECTED: "it is in a protected folder",
    REASON_SECRET_NAME: "its name looks like a secret or a data store",
    REASON_NOT_FILE: "it is not a regular file",
    REASON_MISSING: "it does not exist",
    REASON_TOO_LARGE: "it is larger than the attachment limit",
    REASON_EMPTY: "it is empty",
    REASON_UNREADABLE: "it could not be read",
    REASON_TOO_MANY: "a reply carries at most four files",
    REASON_HARDLINK: "it has other names (hard links), so where it really lives cannot be checked",
    REASON_TIMEOUT: "checking it took too long",
}


@dataclass(frozen=True)
class DeliverableFile:
    """One file that passed every rule, read once into memory."""

    name: str
    data: bytes
    mime: str
    sha256: str

    @property
    def kind(self) -> str:
        """``image`` / ``audio`` / ``video`` / ``document`` — how a channel attaches it."""
        major = self.mime.split("/", 1)[0]
        return major if major in ("image", "audio", "video") else "document"


@dataclass(frozen=True)
class Refusal:
    reason: str

    @property
    def text(self) -> str:
        return REFUSAL_TEXT.get(self.reason, "it may not be sent")


def max_bytes() -> int:
    return min(env_int(MAX_BYTES_ENV, DEFAULT_MAX_BYTES, minimum=1), MAX_BYTES_CEILING)


def _real(path: Path) -> Path | None:
    try:
        return Path(os.path.realpath(path))
    except (OSError, ValueError):
        return None


def _within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def protected_roots() -> list[Path]:
    """Folders a delivery root may never be, or contain, and files are never sent from."""
    from ..paths import data_path

    roots = [data_path("security"), data_path("tokens"), data_path("vault"),
             data_path("secrets"), data_path("config")]
    return [r for r in (_real(p) for p in roots) if r is not None]


#: Folders in the home directory that hold credentials or settings: a delivery root may
#: never be inside one either.
_HOME_PRIVATE = (".ssh", ".gnupg", ".config", ".aws", ".kube", ".docker", ".netrc",
                 ".password-store", ".local/share/keyrings")


def _home_dirs() -> list[Path]:
    homes: list[Path] = []
    home_env = env_str("HOME")
    for raw in (Path.home(), Path(home_env) if home_env else None):
        if raw is not None:
            resolved = _real(raw)
            if resolved is not None and resolved not in homes:
                homes.append(resolved)
    return homes


def _private_home_dirs() -> list[Path]:
    return [home / name for home in _home_dirs() for name in _HOME_PRIVATE]


def _forbidden_root_parents() -> list[Path]:
    """A delivery root that is or contains any of these is refused outright."""
    from ..paths import data_root

    candidates = [Path(os.sep), *_home_dirs(), data_root(), Path(__file__).resolve().parents[3]]
    return [r for r in (_real(p) for p in candidates) if r is not None] + protected_roots()


#: The hub's own output folders, by the names a ``MEDIA:`` line may use for them. ``outputs`` is
#: two folders: the file tools write below ``<data>/workspace``, so what they saved as
#: ``outputs/x`` is looked for there first.
HUB_FOLDERS: dict[str, tuple[tuple[str, ...], ...]] = {
    "outputs": (("workspace", "outputs"), ("outputs",)),
    "reports": (("reports",),),
    "media/generated": (("media", "generated"),),
}


def _default_roots() -> list[Path]:
    from ..paths import data_path

    return [data_path(*parts) for folders in HUB_FOLDERS.values() for parts in folders]


def located(path: str) -> str:
    """The full path of a file named in one of the hub's own folders (:data:`HUB_FOLDERS`);
    any other text as it is. It only spells the path: :func:`resolve` still judges it."""
    from ..paths import data_path

    if not isinstance(path, str) or not path or len(path) > _MAX_PATH or "\x00" in path:
        return path
    for name, folders in HUB_FOLDERS.items():
        if path.startswith(name + "/"):
            spelled = [str(data_path(*parts) / path[len(name) + 1:]) for parts in folders]
            return next((full for full in spelled if os.path.lexists(full)), spelled[-1])
    return path


#: How a file reaches a person in a chat app, and on a page of the hub or in the terminal.
_ARRIVES_IN_CHAT = ("arrives after it: a picture as a photo, a video as a video, sound as a voice note, "
                    "anything else as a document")
_ARRIVES_BELOW = ("stands below it: a picture, sound or a video can be opened there, and every file can be saved")


def guidance(*, below: bool = False) -> str:
    """What the model is told in a turn whose reply can carry files. It names the hub's folders
    and no place on this machine, because the model may run in a cloud. *below*: the owner reads
    the reply on a page of the hub or in the terminal (:mod:`agents.core.reply_attachments`)."""
    limit = max_bytes()
    size = f"{limit // (1024 * 1024)} MB" if limit >= 1024 * 1024 else f"{limit} bytes"
    listed = " (or its full path in another folder the owner approved)" if env_str(DIRS_ENV).strip() else ""
    return ("To send the owner a file with your reply, write a line of its own that says "
            f"MEDIA: outputs/<file name>{listed}. The line is taken out of the reply and the file "
            f"{_ARRIVES_BELOW if below else _ARRIVES_IN_CHAT}. At most {MAX_FILES_PER_REPLY} files of {size} each go with one reply. "
            "Only files saved in outputs/, reports/ or media/generated/ can leave; a picture you "
            "generated is media/generated/<artifact id>.png. Name only a file that exists.")


def allowed_roots() -> list[Path]:
    """The resolved delivery roots in effect now (existing directories only)."""
    roots: list[Path] = []
    forbidden = _forbidden_root_parents()
    configured = [p for p in env_str(DIRS_ENV).split(os.pathsep) if p.strip()]
    for raw, owner_listed in [(p, False) for p in _default_roots()] + [(p, True) for p in configured]:
        candidate = Path(str(raw).strip()).expanduser() if owner_listed else Path(raw)
        if not candidate.is_absolute():
            logger.warning("%s: an entry is not an absolute path; ignored", DIRS_ENV)
            continue
        real = _real(candidate)
        if real is None or not real.is_dir():
            continue
        # A root may not BE a protected place nor CONTAIN one (it would expose it).
        if any(real == bad or _within(bad, real) for bad in forbidden):
            logger.warning("%s: an entry is or contains a protected folder; ignored", DIRS_ENV)
            continue
        if any(_within(real, bad) for bad in protected_roots() + _private_home_dirs()):
            logger.warning("%s: an entry is inside a protected or private folder; ignored", DIRS_ENV)
            continue
        if real not in roots:
            roots.append(real)
    return roots


def _guess_mime(name: str, head: bytes) -> str:
    """The type the bytes prove, else the name's guess. A name-guessed audio type only
    labels the file: ``audio_container.prepare_voice`` decides from the bytes whether it is
    audio at all, and hands ffmpeg nothing it did not recognise (a ``.flac`` that is a
    DASH manifest goes out as a plain document)."""
    from ..artifact_store import sniff
    from .audio_container import MIME as AUDIO_MIME
    from .audio_container import sniff as sniff_audio

    try:
        return sniff(head)
    except Exception:  # noqa: BLE001 — sniff knows a short list; try audio, then the name
        container = sniff_audio(head)
        if container in AUDIO_MIME:
            return AUDIO_MIME[container]
        guessed, _ = mimetypes.guess_type(name)
        return guessed or "application/octet-stream"


_DIR_FLAGS = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
              | getattr(os, "O_CLOEXEC", 0))
_FILE_FLAGS = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
               | getattr(os, "O_CLOEXEC", 0))


def _read_beneath_windows(root: Path, parts: tuple[str, ...], lexical: Path, limit: int) -> bytes | Refusal:
    """Walk ``root/parts…`` on Windows with ``OPEN_REPARSE_POINT`` so links are never followed."""
    import ctypes
    from ctypes import wintypes as w

    from ..checkpoint_windows_fs import WindowsFsRefusal
    from ..persistence.private_file import _windows_native

    api, _, kernel, _ = _windows_native()
    kernel.GetFileType.argtypes = (w.HANDLE,)
    kernel.GetFileType.restype = w.DWORD
    kernel.ReadFile.argtypes = (
        w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p,
    )
    kernel.ReadFile.restype = w.BOOL
    invalid = ctypes.c_void_p(-1).value

    def _open_raw(target: Path, access: int, *, directory: bool) -> int | Refusal:
        flags = 0x00200000 | (0x02000000 if directory else 0)
        handle = kernel.CreateFileW(str(target), access, 0x7, None, 3, flags, None)
        if handle == invalid:
            code = ctypes.get_last_error()
            return Refusal(REASON_MISSING if code in (2, 3) else REASON_SYMLINK)
        return handle

    root_h = _open_raw(root, 0x80, directory=True)
    if isinstance(root_h, Refusal):
        return root_h
    try:
        root_stamp = api.stamp(root_h)
        if not root_stamp.is_directory or root_stamp.delete_pending or root_stamp.reparse_tag or (root_stamp.attributes & 0x400):
            return Refusal(REASON_SYMLINK)
        vol = root_stamp.identity.volume_serial
    except WindowsFsRefusal:
        return Refusal(REASON_UNREADABLE)
    finally:
        kernel.CloseHandle(root_h)

    cur = root
    for part in parts[:-1]:
        cur = cur / part
        dir_h = _open_raw(cur, 0x80, directory=True)
        if isinstance(dir_h, Refusal):
            return dir_h
        try:
            st = api.stamp(dir_h)
            if (not st.is_directory or st.delete_pending or st.reparse_tag
                    or (st.attributes & 0x400) or st.identity.volume_serial != vol):
                return Refusal(REASON_SYMLINK)
        except WindowsFsRefusal:
            return Refusal(REASON_SYMLINK)
        finally:
            kernel.CloseHandle(dir_h)

    final_path = cur / parts[-1]
    lex_h = _open_raw(lexical, 0x80, directory=True)
    if isinstance(lex_h, Refusal):
        return lex_h
    try:
        lex_stamp = api.stamp(lex_h)
        if lex_stamp.reparse_tag or (lex_stamp.attributes & 0x400):
            return Refusal(REASON_SYMLINK)
        if lex_stamp.is_directory or lex_stamp.delete_pending:
            return Refusal(REASON_NOT_FILE)
    except WindowsFsRefusal:
        return Refusal(REASON_NOT_FILE)
    finally:
        kernel.CloseHandle(lex_h)

    file_h = _open_raw(final_path, 0x80000000 | 0x80, directory=False)
    if isinstance(file_h, Refusal):
        return file_h
    try:
        if kernel.GetFileType(file_h) != 1:
            return Refusal(REASON_NOT_FILE)
        fst = api.stamp(file_h)
        if fst.reparse_tag or (fst.attributes & 0x400) or fst.identity != lex_stamp.identity:
            return Refusal(REASON_SYMLINK)
        if fst.is_directory or fst.delete_pending:
            return Refusal(REASON_NOT_FILE)
        if fst.links > 1:
            return Refusal(REASON_HARDLINK)
        if fst.size > limit:
            return Refusal(REASON_TOO_LARGE)
        if fst.size == 0:
            return Refusal(REASON_EMPTY)
        chunks: list[bytes] = []
        total = 0
        while True:
            buf = ctypes.create_string_buffer(65536)
            got = w.DWORD(0)
            if not kernel.ReadFile(file_h, buf, 65536, ctypes.byref(got), None):
                return Refusal(REASON_UNREADABLE)
            if got.value == 0:
                break
            total += got.value
            if total > limit:
                return Refusal(REASON_TOO_LARGE)
            chunks.append(buf.raw[: got.value])
        return b"".join(chunks)
    except (OSError, WindowsFsRefusal):
        return Refusal(REASON_UNREADABLE)
    finally:
        kernel.CloseHandle(file_h)


def _open_beneath(root: Path, parts: tuple[str, ...]) -> int:
    """Open ``root/parts…`` one component at a time, each relative to the directory
    opened before it and with ``O_NOFOLLOW``: a folder swapped for a link at any moment
    fails the walk instead of being followed (openat2 RESOLVE_BENEATH, portably). The
    file itself opens non-blocking, so a FIFO or device cannot hold the call."""
    fd = os.open(root, _DIR_FLAGS)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = nxt
        return os.open(parts[-1], _FILE_FLAGS, dir_fd=fd)
    finally:
        os.close(fd)


def resolve(path: str, *, roots: list[Path] | None = None) -> DeliverableFile | Refusal:
    """Check *path* against every rule and read it, or say why it may not be sent."""
    if not isinstance(path, str) or not path or len(path) > _MAX_PATH or "\x00" in path:
        return Refusal(REASON_NOT_ABSOLUTE)
    raw = Path(path.strip())
    if not raw.is_absolute():
        return Refusal(REASON_NOT_ABSOLUTE)
    if ".." in raw.parts:
        return Refusal(REASON_TRAVERSAL)
    roots = allowed_roots() if roots is None else [r for r in (_real(p) for p in roots) if r]
    lexical = Path(os.path.normpath(raw))
    # The lexical path must already be under a root (as the owner configured it, or its
    # resolved form), and the resolved path must be too: no link may lead out.
    real = _real(lexical)
    if real is None:
        return Refusal(REASON_MISSING)
    if not any(_within(real, root) for root in roots):
        return Refusal(REASON_OUTSIDE)
    if any(_within(real, bad) for bad in protected_roots()):
        return Refusal(REASON_PROTECTED)
    try:
        st = os.lstat(lexical)
    except FileNotFoundError:
        return Refusal(REASON_MISSING)
    except OSError:
        return Refusal(REASON_UNREADABLE)
    if stat.S_ISLNK(st.st_mode) or (getattr(st, "st_file_attributes", 0) & 0x400):
        return Refusal(REASON_SYMLINK)
    if not stat.S_ISREG(st.st_mode):   # a FIFO, socket or device is never opened
        return Refusal(REASON_NOT_FILE)
    root = next(r for r in roots if _within(real, r))
    rel_parts = real.relative_to(root).parts
    if not rel_parts:
        return Refusal(REASON_NOT_FILE)
    if any(part.startswith(".") for part in rel_parts):
        return Refusal(REASON_PROTECTED)
    if _SECRET_NAME.search(real.name.lower()):
        return Refusal(REASON_SECRET_NAME)
    limit = max_bytes()
    if os.name == "nt":
        win_result = _read_beneath_windows(root, rel_parts, lexical, limit)
        if isinstance(win_result, Refusal):
            return win_result
        data = win_result
    else:
        try:
            fd = _open_beneath(root, rel_parts)
        except FileNotFoundError:
            return Refusal(REASON_MISSING)
        except OSError:
            # ELOOP / ENOTDIR: a component became a link (or something else) on the way.
            return Refusal(REASON_SYMLINK)
        try:
            fst = os.fstat(fd)
            if not stat.S_ISREG(fst.st_mode):
                return Refusal(REASON_NOT_FILE)
            if (fst.st_ino, fst.st_dev) != (st.st_ino, st.st_dev):
                # The path checked and the file opened are not the same file.
                return Refusal(REASON_SYMLINK)
            if fst.st_nlink > 1:
                # A hard link can carry a protected file into an approved folder.
                return Refusal(REASON_HARDLINK)
            if fst.st_size > limit:
                return Refusal(REASON_TOO_LARGE)
            if fst.st_size == 0:
                return Refusal(REASON_EMPTY)
            os.set_blocking(fd, True)   # a regular file: ordinary reads from here
            chunks, total = [], 0
            while True:
                block = os.read(fd, 1 << 16)
                if not block:
                    break
                total += len(block)
                if total > limit:   # the file grew after fstat
                    return Refusal(REASON_TOO_LARGE)
                chunks.append(block)
        except OSError:
            return Refusal(REASON_UNREADABLE)
        finally:
            os.close(fd)
        data = b"".join(chunks)
    if not data:
        return Refusal(REASON_EMPTY)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", real.name)[:96] or "file"
    return DeliverableFile(name=name, data=data, mime=_guess_mime(name, data),
                           sha256=hashlib.sha256(data).hexdigest())


def described(item: DeliverableFile, path: str) -> dict:
    """*item* as an approval request holds it, written so that a chat can show all of it: the
    digest in groups and a generated picture by the start of its id (a long run of random
    letters is masked there as a key would be), a folder of the hub from its data root."""
    from ..paths import data_root
    from ..security.scanner import looks_like_high_entropy_secret

    folder = Path(os.path.normpath(path)).parent
    shown = next((folder.relative_to(root).as_posix() for root in (data_root(), _real(data_root()))
                  if root is not None and _within(folder, root)), str(folder))
    stem, dot, suffix = item.name.rpartition(".")
    name = f"{(stem or suffix)[:8]}...{dot}{suffix if dot else ''}" if looks_like_high_entropy_secret(item.name) else item.name
    return {"folder": shown, "name": name, "mime": item.mime, "bytes": len(item.data),
            "sha256": " ".join(item.sha256[at:at + 8] for at in range(0, 64, 8))}


def find_described(file: dict) -> DeliverableFile | None:
    """The file an approved request holds (:func:`described`): the one in that folder with that
    size and digest, judged by every rule again. None when it is changed, moved or gone."""
    from ..paths import data_root

    try:
        with os.scandir(data_root() / file["folder"]) as entries:
            same_size = [entry.path for entry in entries if entry.is_file(follow_symlinks=False)
                         and entry.stat(follow_symlinks=False).st_size == file["bytes"]]
    except OSError:
        return None
    for path in sorted(same_size):
        item = resolve(path)
        if isinstance(item, DeliverableFile) and item.sha256 == file["sha256"].replace(" ", ""):
            return item
    return None


def extract_directives(text: str) -> tuple[str, list[str]]:
    """Split a reply into its words and the ``MEDIA:`` paths it names (in order, unique).

    Only a line of its own outside a fenced code block counts: an example in a code
    block or a quoted line (``> MEDIA: …``) is text and stays as it is."""
    if not isinstance(text, str) or "MEDIA:" not in text:
        return text, []
    paths: list[str] = []
    kept: list[str] = []
    fenced = False
    for line in text.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            kept.append(line)
            continue
        match = None if fenced else _DIRECTIVE.fullmatch(line.rstrip("\r"))
        if match is None:
            kept.append(line)
            continue
        found = match.group("path").strip().strip("`'\"")
        if found and found not in paths:
            paths.append(found)
    if not paths:
        return text, []
    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    return cleaned, paths


def strip_partial(text: str) -> str:
    """For a reply still being written: drop finished ``MEDIA:`` lines and hold back a
    last line that may become one, so a path is never shown while streaming."""
    if not isinstance(text, str):
        return text
    lines = text.split("\n")
    last = lines.pop()
    shown = [line for line in lines if not _DIRECTIVE.fullmatch(line.rstrip("\r"))]
    head = last.lstrip()
    if not head or not ("MEDIA:".startswith(head) or head.startswith("MEDIA:")):
        shown.append(last)
    return "\n".join(shown)


class DirectiveFilter:
    """A reply without its ``MEDIA:`` lines, given out as it is written.

    :meth:`feed` returns only what is new and safe to show: a line that may still become a
    directive waits, and so do the line breaks before it, because the breaks around a line that
    is taken out go with it. Text without a directive comes out as it went in (the breaks at its
    end stay behind). What counts as a directive is what :func:`extract_directives` counts."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        self._line = ""          # the line being written
        self._begun = False      # part of it is out already, so it cannot be a directive
        self._gap = ""           # line breaks and blank lines held since the last words
        self._dropped = False    # a directive was taken out of that gap
        self._empty = True       # nothing is out yet
        self._fenced = False

    def _out(self, piece: str) -> str:
        gap = self._gap
        if self._dropped:
            gap = "" if self._empty else "\n\n" if gap.count("\n") > 1 else "\n"
        self._gap, self._dropped, self._empty = "", False, False
        return gap + piece

    def _path(self, line: str) -> str:
        match = None if self._fenced else _DIRECTIVE.fullmatch(line.rstrip("\r"))
        return match.group("path").strip().strip("`'\"") if match else ""

    def _close(self, line: str, ending: str) -> str:
        """One finished line, or what is left of one whose beginning is out."""
        begun, self._begun = self._begun, False
        if not begun:
            path = self._path(line)
            if path:
                if path not in self.paths:
                    self.paths.append(path)
                self._dropped = True
                return ""
            if not line.strip():
                self._gap += line + ending
                return ""
            shown = self._out(line)
        else:
            shown = line
        self._gap += ending
        return shown

    def feed(self, piece: str) -> str:
        *lines, last = piece.split("\n")
        return "".join([self._feed_line(line + "\n") for line in lines] + [self._feed_line(last)])

    def _feed_line(self, part: str) -> str:
        ended = part.endswith("\n")
        words = part[:-1] if ended else part
        whole = self._line + words
        if ended:
            fence = whole.lstrip().startswith(("```", "~~~"))
            shown = self._close(words if self._begun else whole, "\n")
            self._line, self._fenced = "", self._fenced != fence
            return shown
        self._line = whole
        if self._begun:
            return words
        head = whole.lstrip()
        if not head or (not self._fenced and ("MEDIA:".startswith(head) or head.startswith("MEDIA:"))):
            return ""
        self._begun = True
        return self._out(whole)

    def finish(self) -> str:
        """What was still held when the reply ended."""
        line, self._line = self._line, ""
        if self._begun or not line:
            return ""
        return self._close(line, "")


def split_reply(text: str) -> tuple[str, list[str]]:
    """The words of a finished reply and the paths its directives name, by :class:`DirectiveFilter`:
    a page that showed the reply as it was written ends with exactly these words."""
    if not isinstance(text, str) or "MEDIA:" not in text:
        return text, []
    reading = DirectiveFilter()
    words = reading.feed(text) + reading.finish()
    return (words, reading.paths) if reading.paths else (text, [])


def unattached(text: str) -> str:
    """*text* for a channel that carries no files: each ``MEDIA:`` line says so, with the file's
    name and never its folder."""
    if not isinstance(text, str) or "MEDIA:" not in text:
        return text
    lines, fenced = [], False
    for line in text.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        match = None if fenced else _DIRECTIVE.fullmatch(line.rstrip("\r"))
        if match is not None:
            name = re.split(r"[\\/]", match.group("path").strip("`'\""))[-1]
            line = f"[file {name}: not sent, this channel carries no files]"
        lines.append(line)
    return "\n".join(lines)


def refusal_line(index: int, refusal: Refusal) -> str:
    return f"Attachment {index} was not sent: {refusal.text}."


__all__ = [
    "DIRS_ENV", "DeliverableFile", "DirectiveFilter", "HUB_FOLDERS", "MAX_BYTES_ENV", "MAX_FILES_PER_REPLY", "REFUSAL_TEXT",
    "Refusal", "allowed_roots", "described", "extract_directives", "find_described", "guidance", "located", "max_bytes",
    "protected_roots", "refusal_line", "resolve", "split_reply", "strip_partial", "unattached",
]
