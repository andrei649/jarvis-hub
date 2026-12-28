"""An extension out of a Git repository, at the one commit the owner reviewed (H148).

The owner gives an address. The branch or tag in it is turned into a commit before anything is read,
and from then on only the commit counts: what he reads, what the card names and what is installed are
the same bytes, however the branch moves meanwhile. Nothing here installs: :func:`read_extension`
answers an ordinary :class:`~.submission.AuthoredExtension`, which takes the same road as a folder
from his own disk, card included.

The hub fetched it, so the provenance is the hub's own word and not the owner's. It says where the
bytes were served. It does not say who wrote them: a Git server may serve, under the address of a
repository, a commit that belongs to a copy of it by somebody else.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from .git_read import COMMIT, Ask, GitRefused, GitRepository, Snapshot
from .manifest import MAX_MANIFEST_BYTES
from .submission import (
    DESCRIPTOR_FILE,
    MAX_SOURCE_BYTES,
    SOURCE_FILE,
    TEST_FILE,
    AuthoredExtension,
    SubmissionError,
    _descriptor_object,
    _text,
    from_parts,
)

MAX_ADDRESS = 400
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+~-]{0,127}")
_REF = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+/-]{0,199}")
_SHORT = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
_FILES = (DESCRIPTOR_FILE, SOURCE_FILE, TEST_FILE)
_REGULAR = frozenset({"100644", "100755", "100664"})


@dataclass(frozen=True, slots=True)
class Address:
    """``url`` without a branch in it, ``ref`` a branch, tag or commit ("" is the default branch),
    ``path`` the folder of the extension ("" is the top of the repository)."""

    url: str
    ref: str = ""
    path: str = ""

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or ""


@dataclass(frozen=True, slots=True)
class Fetched:
    address: Address
    commit: str
    authored: AuthoredExtension


def valid_path(path: str) -> bool:
    parts = path.split("/")
    return path == "" or (len(path) <= 256 and len(parts) <= 8 and all(_PART.fullmatch(part) for part in parts))


def valid_ref(ref: str) -> bool:
    return ref == "" or (_REF.fullmatch(ref) is not None and ".." not in ref and "//" not in ref
                         and not ref.endswith(("/", ".", ".lock")))


def parse_address(text: str, ref: str = "", path: str = "") -> Address:
    """``https://host/owner/repo[.git]``, the page of a folder of it on GitHub or GitLab
    (``…/tree/<ref>/<folder>``), or ``owner/repo`` for GitHub. *ref* and *path* say it plainly and win."""
    def refused(why: str) -> GitRefused:
        return GitRefused("invalid_git_address", why)

    text = text.strip() if isinstance(text, str) else ""
    if not text or len(text) > MAX_ADDRESS or not text.isprintable() or " " in text:
        raise refused("give the address of a Git repository, such as https://github.com/owner/repo")
    if _SHORT.fullmatch(text):
        text = f"https://github.com/{text}"
    try:
        parts = urlsplit(text)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        raise refused("that is no address") from None
    if parts.scheme.lower() != "https":
        raise refused("Nerva reads a repository over https:// only, not over ssh, git, http or from a file")
    if "@" in parts.netloc:
        raise refused("leave the user name and the password out of the address: Nerva reads public repositories, and an "
                      "address is shown and kept")
    if parts.query or parts.fragment or "?" in text or "#" in text:
        raise refused("the address may not hold ? or #; name the branch with --ref (Branch, tag or commit) instead")
    if _HOST.fullmatch(host) is None or (port is not None and not 1 <= port <= 65535):
        raise refused("the address has to name a public host by its name, such as github.com")
    names = [part for part in parts.path.split("/") if part]
    seen_ref = seen_path = ""
    if "tree" in names[2:-1] and (host == "github.com" or "-" in names):
        at = names.index("tree", 2)
        seen_ref, seen_path = names[at + 1], "/".join(names[at + 2:])
        names = names[:at - 1] if names[at - 1] == "-" else names[:at]
    if not 1 <= len(names) <= 8 or not all(_PART.fullmatch(part) for part in names):
        raise refused("the path of the address is not one of a repository")
    ref, path = ref.strip() or seen_ref, path.strip().strip("/") or seen_path
    if not valid_ref(ref):
        raise refused("that is no name of a branch, a tag or a commit")
    if not valid_path(path):
        raise refused("the folder has to be a plain path inside the repository, such as extensions/boats")
    return Address(f"https://{host}{f':{port}' if port not in (None, 443) else ''}/{'/'.join(names)}", ref, path)


async def open_repository(address: Address, ask: Ask) -> tuple[Address, GitRepository]:
    """The repository, with ``.git`` added when the server wants it there."""
    try:
        return address, await GitRepository(address.url, ask).open()
    except GitRefused as exc:
        if address.url.endswith(".git") or exc.reason not in {"address_moved", "not_a_git_repository"}:
            raise
        first = exc
    longer = replace(address, url=f"{address.url}.git")
    try:
        return longer, await GitRepository(longer.url, ask).open()
    except GitRefused as exc:
        raise (first if exc.reason in {"address_moved", "not_a_git_repository"} else exc) from None


def _where(path: str) -> str:
    return f"the folder {path}" if path else "the top folder"


def three_files(snapshot: Snapshot, path: str) -> dict[str, str]:
    """name -> object id of the three files of an extension in *path*."""
    entries = snapshot.folder(path)
    if entries is None:
        raise GitRefused("folder_not_found", f"that commit has no folder {path}")
    if DESCRIPTOR_FILE not in entries:
        found = [item for item in snapshot.folders_with(DESCRIPTOR_FILE, path, 12) if valid_path(item)]
        raise GitRefused("no_extension_there", f"{_where(path)} holds no {DESCRIPTOR_FILE}" + (
            f"; there is one in: {', '.join(found[:12])}. Name the folder with --path (Folder)" if found else ""))
    for name in _FILES:
        if name not in entries:
            raise GitRefused("file_missing", f"{_where(path)} holds no {name}")
        if entries[name][0] not in _REGULAR:
            raise GitRefused("file_not_regular", f"{name} is a link or another repository, not a file")
    return {name: entries[name][1] for name in _FILES}


async def read_extension(address: Address, ask: Ask, *, provenance: dict | None = None) -> Fetched:
    """The extension at *address*, at the commit its branch, tag or commit names now."""
    address, repository = await open_repository(address, ask)
    snapshot = await repository.at(await repository.resolve(address.ref))
    ids = await asyncio.to_thread(three_files, snapshot, address.path)
    held = await snapshot.files(list(ids.values()), MAX_SOURCE_BYTES)
    descriptor = held[ids[DESCRIPTOR_FILE]]
    if len(descriptor) > MAX_MANIFEST_BYTES:
        raise SubmissionError("file_too_large", DESCRIPTOR_FILE)
    came = {"kind": "git", "url": address.url, "commit": snapshot.commit,
            **({"path": address.path} if address.path else {}),
            **({"ref": address.ref} if address.ref and COMMIT.fullmatch(address.ref) is None else {}),
            **(provenance or {})}
    authored = from_parts(_descriptor_object(descriptor), _text(held[ids[SOURCE_FILE]], SOURCE_FILE),
                          _text(held[ids[TEST_FILE]], TEST_FILE))
    return Fetched(address, snapshot.commit, replace(authored, provenance=came))


def readable(text: str) -> tuple[str, int]:
    """*text* the way a reviewer has to see it, and how many characters of it a screen would hide or
    reorder: each of those is written out as ``\\uXXXX``."""
    from agents.core.security.quarantine import strip_format_chars

    out, hidden = [], 0
    for ch in text.replace("\r\n", "\n"):
        if ch in "\n\t" or (ch.isprintable() and strip_format_chars(ch) == ch):
            out.append(ch)
        else:
            hidden += 1
            out.append(f"\\u{ord(ch):04x}" if ord(ch) < 0x10000 else f"\\U{ord(ch):08x}")
    return "".join(out), hidden


__all__ = ["Address", "Fetched", "open_repository", "parse_address", "read_extension", "readable", "three_files",
           "valid_path", "valid_ref"]
