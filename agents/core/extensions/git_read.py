"""Read a few files of a public Git repository at one exact commit, without the ``git`` program (H148).

Any Git server that speaks protocol version 2 over HTTPS is read the same way: ask for the refs,
ask for one commit and its folders, ask for the files that are wanted. There is no checkout, no
hook, no submodule and no filter program, because no program runs at all: what arrives is a pack,
and a pack is data. Every object is named by the SHA-1 of its content, so the files are the ones the
commit names or they are refused; what the owner reviews is bound by SHA-256 on top of that.

The caller gives :data:`Ask`, one HTTP request through the hub's governed client. Nothing the
server says reaches an error message: a refusal is a code and a sentence of ours.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import zlib
from collections import deque
from collections.abc import Awaitable, Callable

#: ``ask(method, url, body, limit)`` answers the body of a 200, or raises :class:`GitRefused`.
Ask = Callable[[str, str, bytes | None, int], Awaitable[bytes]]

COMMIT = re.compile(r"[0-9a-f]{40}")
MAX_REFS_BYTES = 4 * 1024 * 1024
MAX_PACK_BYTES = 32 * 1024 * 1024
MAX_OBJECT_BYTES = 128 * 1024 * 1024
MAX_OBJECTS = 200_000
_FLUSH, _DELIM = object(), object()
_WINDOW = 4096
#: Far more than a real answer has, and few enough that a hostile one cannot keep the hub busy.
MAX_PACKETS = 200_000
MAX_VISITED = 400_000
_DELTA_ROUNDS = 64
_FOLDER = ("40000", "040000")
_TYPES = {1: "commit", 2: "tree", 3: "blob", 4: "tag"}


class GitRefused(ValueError):
    def __init__(self, reason: str, detail: str):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def _not_git() -> GitRefused:
    return GitRefused("not_a_git_repository", "that address did not answer like a Git repository that can be read over "
                                              "HTTPS (Git protocol version 2)")


def _broken() -> GitRefused:
    return GitRefused("git_answer_damaged", "the answer of the Git server was damaged or incomplete; nothing of it was used")


def _too_large() -> GitRefused:
    return GitRefused("repository_too_large", "that commit holds more than Nerva reads for an extension; ask its author for "
                                              "a repository of its own, or give Nerva the folder from your disk")


# ── the wire ─────────────────────────────────────────────────────────────────

def _line(text: str) -> bytes:
    raw = text.encode("utf-8") + b"\n"
    return f"{len(raw) + 4:04x}".encode("ascii") + raw


def _packets(raw: bytes) -> list:
    found, at = [], 0
    while at < len(raw):
        if len(found) >= MAX_PACKETS:
            raise _broken()
        try:
            size = int(raw[at:at + 4], 16)
        except ValueError:
            raise _broken() from None
        if size in (0, 1, 2):
            found.append(_DELIM if size == 1 else _FLUSH)
            at += 4
        elif size < 4 or at + size > len(raw):
            raise _broken()
        else:
            found.append(raw[at + 4:at + size])
            at += size
    return found


def _command(name: str, arguments: list[str]) -> bytes:
    return (_line(f"command={name}") + _line("agent=nerva") + _line("object-format=sha1") + b"0001"
            + b"".join(_line(item) for item in arguments) + b"0000")


class GitRepository:
    """One repository at one address. ``open`` first."""

    def __init__(self, url: str, ask: Ask) -> None:
        self.url = url
        self._ask = ask
        self._filter = False

    async def open(self) -> GitRepository:
        packets = _packets_or_not_git(await self._ask("GET", f"{self.url}/info/refs?service=git-upload-pack", None,
                                                      MAX_REFS_BYTES))
        words = [item.strip() for item in packets if isinstance(item, bytes)]
        if b"version 2" not in words:
            raise _not_git()
        for word in words:
            if word.startswith(b"object-format=") and word != b"object-format=sha1":
                raise GitRefused("git_format_unsupported", "that repository names its commits by SHA-256, which Nerva does "
                                                           "not read yet")
            if word.startswith(b"fetch="):
                self._filter = b"filter" in word[6:].split()
        return self

    async def _call(self, name: str, arguments: list[str], limit: int) -> list:
        packets = await asyncio.to_thread(_packets, await self._ask("POST", f"{self.url}/git-upload-pack", _command(name, arguments), limit))
        for item in packets:
            if isinstance(item, bytes) and item.startswith(b"ERR "):
                raise _missing_commit() if name == "fetch" else _broken()
        return packets

    async def resolve(self, ref: str) -> str:
        """The commit that *ref* (a branch, a tag, a commit, or "" for the default branch) names now."""
        if COMMIT.fullmatch(ref):
            return ref
        names = [f"refs/tags/{ref}", f"refs/heads/{ref}"] if ref else ["HEAD"]
        found: dict[str, str] = {}
        for item in await self._call("ls-refs", ["peel", *(f"ref-prefix {name}" for name in names)], MAX_REFS_BYTES):
            if not isinstance(item, bytes):
                continue
            words = item.decode("utf-8", errors="replace").split()
            if len(words) >= 2 and words[1] in names:
                peeled = next((word[7:] for word in words[2:] if word.startswith("peeled:")), words[0])
                if COMMIT.fullmatch(peeled):
                    found[words[1]] = peeled
        if len(set(found.values())) > 1:
            raise GitRefused("ref_ambiguous", "that repository has a tag and a branch of this name at different commits; "
                                              "name the commit")
        if not found:
            raise GitRefused("ref_not_found", "that repository has no branch or tag of this name" if ref else
                             "that repository has no default branch, so name a branch, a tag or a commit")
        return next(iter(found.values()))

    async def _objects(self, wants: list[str], arguments: list[str], limit: int) -> dict[str, tuple[str, bytes]]:
        packets = await self._call("fetch", ["no-progress", "ofs-delta", *arguments,
                                             *(f"want {oid}" for oid in wants), "done"], limit)
        try:
            start = packets.index(b"packfile\n") + 1
        except ValueError:
            raise _broken() from None
        pack = bytearray()
        for item in packets[start:]:
            if not isinstance(item, bytes):
                break
            if item[:1] == b"\x01":
                pack += item[1:]
            elif item[:1] == b"\x03":
                raise _missing_commit()
        return await asyncio.to_thread(unpack, bytes(pack))

    async def at(self, commit: str) -> Snapshot:
        """The folders of *commit*, and of its files whatever the server sent along."""
        objects = await self._objects([commit], ["deepen 1", *(["filter blob:none"] if self._filter else [])], MAX_PACK_BYTES)
        kind, body = objects.get(commit, ("", b""))
        if kind != "commit" or not body.startswith(b"tree ") or COMMIT.fullmatch(body[5:45].decode("ascii", "replace")) is None:
            raise _missing_commit()
        return Snapshot(self, commit, body[5:45].decode("ascii"), objects)


def _missing_commit() -> GitRefused:
    return GitRefused("commit_not_found", "that repository does not serve this commit")


def _packets_or_not_git(raw: bytes) -> list:
    try:
        return _packets(raw)
    except GitRefused:
        raise _not_git() from None


class Snapshot:
    def __init__(self, repository: GitRepository, commit: str, tree: str, objects: dict[str, tuple[str, bytes]]) -> None:
        self._repository = repository
        self.commit = commit
        self._root = tree
        self._objects = objects
        self._known: dict[str, str] = {}        # folders found below; a big folder above is not read again for each

    def _entries(self, oid: str) -> dict[str, tuple[str, str]]:
        """name -> (mode, id) of one folder. A name that is no text is left out: nothing of ours has one."""
        kind, body = self._objects.get(oid, ("", b""))
        if kind != "tree":
            raise _broken()
        found, at = {}, 0
        while at < len(body):
            space, end = body.find(b" ", at), body.find(b"\0", at)
            if space < 0 or end < space or end + 21 > len(body):
                raise _broken()
            with contextlib.suppress(UnicodeDecodeError):
                found[body[space + 1:end].decode("utf-8")] = (body[at:space].decode("ascii"), body[end + 1:end + 21].hex())
            at = end + 21
        return found

    def _folder_id(self, path: str) -> str | None:
        if path in self._known:
            return self._known[path]
        oid = self._root
        for part in path.split("/") if path else []:
            mode, oid = self._entries(oid).get(part, ("", ""))
            if mode not in _FOLDER:
                return None
        return oid

    def folder(self, path: str) -> dict[str, tuple[str, str]] | None:
        """The entries of the folder *path* ("" is the top), or None when there is no such folder."""
        oid = self._folder_id(path)
        return None if oid is None else self._entries(oid)

    def folders_with(self, name: str, under: str, limit: int) -> list[str]:
        """The folders below *under* that hold a file *name*, in order, at most *limit* and one more."""
        start = self._folder_id(under)
        found, waiting, seen = [], deque([(under, start, 0)] if start else []), 0
        while waiting and len(found) <= limit:
            path, oid, depth = waiting.popleft()
            entries = self._entries(oid)
            seen += len(entries) + 1
            if seen > MAX_VISITED:
                raise _too_large()
            if name in entries:
                found.append(path)
                self._known[path] = oid
            waiting.extend((f"{path}/{child}" if path else child, below, depth + 1)
                           for child, (mode, below) in sorted(entries.items())
                           if mode in _FOLDER and depth < 6 and "/" not in child)
        return found

    async def files(self, wanted: list[str], limit: int, *, leave_out: bool = False) -> dict[str, bytes]:
        """object id -> bytes of these files, each at most *limit* long; a longer one is a refusal, or
        with *leave_out* not in the answer."""
        absent = sorted({oid for oid in wanted if oid not in self._objects})
        if absent:
            # Compressed text is smaller than text; the room for headers is generous and still bounded.
            self._objects.update(await self._repository._objects(absent, [], len(absent) * (limit + 4096) + 65536))
        found = {}
        for oid in wanted:
            kind, body = self._objects.get(oid, ("", b""))
            if kind != "blob":
                raise _broken()
            if len(body) <= limit:
                found[oid] = body
            elif not leave_out:
                raise GitRefused("file_too_large", "a file of the extension is larger than Nerva takes")
        return found


# ── the pack ─────────────────────────────────────────────────────────────────

def _inflate(view: memoryview, at: int, size: int) -> tuple[bytes, int]:
    stream, out = zlib.decompressobj(), bytearray()
    while not stream.eof:
        chunk = bytes(view[at:at + _WINDOW])
        try:
            made = stream.decompress(chunk, size + 1 - len(out))
        except zlib.error:
            raise _broken() from None
        used = len(chunk) - len(stream.unused_data) - len(stream.unconsumed_tail)
        out += made
        at += used
        if len(out) > size or (not used and not made and not stream.eof):
            raise _broken()
    if len(out) != size:
        raise _broken()
    return bytes(out), at


def _apply(base: bytes, delta: bytes, room: int) -> bytes:
    at = 0

    def number() -> int:
        nonlocal at
        value = shift = 0
        while True:
            byte = delta[at]
            at += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return value
            if shift > 63:
                raise _broken()

    try:
        if number() != len(base):
            raise _broken()
        size, out = number(), bytearray()
        if size > room:
            raise _too_large()
        while at < len(delta):
            op = delta[at]
            at += 1
            if op & 0x80:
                offset = length = 0
                for bit in range(4):
                    if op & (1 << bit):
                        offset |= delta[at] << (8 * bit)
                        at += 1
                for bit in range(3):
                    if op & (0x10 << bit):
                        length |= delta[at] << (8 * bit)
                        at += 1
                length = length or 0x10000
                if offset + length > len(base):
                    raise _broken()
                out += base[offset:offset + length]
            elif op:
                out += delta[at:at + op]
                at += op
            else:
                raise _broken()
            if len(out) > size:
                raise _broken()
    except IndexError:
        raise _broken() from None
    if len(out) != size:
        raise _broken()
    return bytes(out)


def _name(kind: str, body: bytes) -> str:
    # Git's own name of an object; what the owner approves is pinned by SHA-256 (submission.py).
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 - git names its objects so
    return hashlib.sha1(f"{kind} {len(body)}\0".encode("ascii") + body, usedforsecurity=False).hexdigest()


def unpack(pack: bytes) -> dict[str, tuple[str, bytes]]:
    """object id -> (kind, bytes) of a whole pack, or a refusal. Bounded in count and in size."""
    if (len(pack) < 32 or pack[:8] != b"PACK\0\0\0\2"
            # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 - git names its objects so
            or hashlib.sha1(pack[:-20], usedforsecurity=False).digest() != pack[-20:]):
        raise _broken()
    count = int.from_bytes(pack[8:12], "big")
    if count > MAX_OBJECTS:
        raise _too_large()
    view, at, room = memoryview(pack)[:-20], 12, MAX_OBJECT_BYTES
    ready: dict[int, tuple[str, bytes]] = {}
    named: dict[str, tuple[str, bytes]] = {}
    waiting: list[tuple[int, int | str, bytes]] = []
    try:
        for _ in range(count):
            start, byte = at, view[at]
            at += 1
            kind, size, shift = (byte >> 4) & 7, byte & 15, 4
            while byte & 0x80:
                byte = view[at]
                at += 1
                size |= (byte & 0x7F) << shift
                shift += 7
                if shift > 60:
                    raise _broken()
            base: int | str = ""
            if kind == 6:
                byte = view[at]
                at += 1
                back = byte & 0x7F
                while byte & 0x80:
                    byte = view[at]
                    at += 1
                    back = ((back + 1) << 7) | (byte & 0x7F)
                base = start - back
            elif kind == 7:
                base = bytes(view[at:at + 20]).hex()
                at += 20
            elif kind not in _TYPES:
                raise _broken()
            if size > room:
                raise _too_large()
            room -= size
            body, at = _inflate(view, at, size)
            if kind in _TYPES:
                ready[start] = named[_name(_TYPES[kind], body)] = (_TYPES[kind], body)
            else:
                waiting.append((start, base, body))
    except IndexError:
        raise _broken() from None
    if at != len(view):
        raise _broken()
    for _ in range(_DELTA_ROUNDS):      # a base comes before what is made from it, all but always
        if not waiting:
            break
        left = []
        for start, base, delta in waiting:
            found = ready.get(base) if isinstance(base, int) else named.get(base)
            if found is None:
                left.append((start, base, delta))
                continue
            body = _apply(found[1], delta, room)
            room -= len(body)
            ready[start] = named[_name(found[0], body)] = (found[0], body)
        waiting = left
    if waiting:
        raise _broken()
    return named


__all__ = ["COMMIT", "Ask", "GitRefused", "GitRepository", "Snapshot", "unpack"]
