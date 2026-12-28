"""Checkpoints of a folder on a declared SSH target, and putting them back (H442).

Before an approved command that can delete or replace files runs on another machine, the files
of its folder are copied into this hub's checkpoint store; when it ended, or the connection to
it was lost, they are read again. A restore compares each file with what is on the machine at
that moment and writes only where it still is what the command left.

This module moves bytes and keeps rows. It decides nothing: the runner calls it for a command
that already passed the target policy, the approval and the kernel, and the checkpoint
controller calls it for an approved restore, with the check it repeats before anything is written.

What the far side needs is a POSIX shell with ``find``, ``tar`` and ``cmp``. Its answers are
untrusted: every name, size and count is checked here before it is used.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import io
import json
import logging
import posixpath
import re
import secrets
import shlex
import sqlite3
import tarfile
import time
from base64 import b64decode
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .env_config import env_flag, env_json_object
from .environments.local_transport import destructive_argv
from .file_checkpoint_history import (
    _EXCLUDED_DIRS,
    _EXCLUDED_SUFFIXES,
    MAX_CAPTURE_BYTES,
    MAX_NAMED_SKIPS,
    MAX_SCOPE_BYTES,
    MAX_SCOPE_DEPTH,
    MAX_SCOPE_FILES,
    CheckpointRefusal,
    FileCheckpointHistory,
    _canonical_selection,
    _locked,
)
from .file_tools import FileScope, SnapshotStore, looks_secret_name

logger = logging.getLogger("jarvis.remote_checkpoint")

SSH_FLAG = "JARVIS_TERMINAL_SSH_HOST"
#: How long one look at the other machine, or one step of putting files back, may take.
EXCHANGE_SECONDS = 120
_MAX_ARCHIVE = MAX_SCOPE_BYTES + 32 * 1024 * 1024
_ROOT = re.compile(r"ssh://([A-Za-z0-9][A-Za-z0-9_-]{0,63})(/[^\x00-\x1f\x7f-\x9f]*)")
_STAGE = ".nerva-history-"
_ABSENT = (False, hashlib.sha256(b"").hexdigest(), 0, 0)
_NO_ROOM = ("Nothing ran: there is no room to keep the files as they were. The owner clears old checkpoints with "
            "`nerva checkpoints clear --execute`.")

_WHY = {
    "folder_missing": "the folder is not there, or the account may not open it",
    "scope_file_limit": f"the folder holds more than {MAX_SCOPE_FILES} files or folders",
    "scope_byte_limit": f"the files of the folder are more than {MAX_SCOPE_BYTES >> 20} MiB",
    "scope_too_broad": "the folder is the whole disk of that machine",
    "remote_changed_during_capture": "files changed while they were being read",
    "remote_capture_invalid": ("the answer was not one of a POSIX shell with find, tar and cmp, which this needs; "
                               "a Windows target has none"),
    "timeout": f"it took longer than {EXCHANGE_SECONDS} seconds",
    "ssh_error": "the machine could not be reached",
    "root_changed": "the folder is not the one that was kept; it was made again or moved",
    "remote_target_not_allowed": "the owner no longer declares this folder of this machine, or its switches are off",
    "remote_host_key_changed": "the pinned key of the machine is not the one it had",
    "command_still_running": "the command of this checkpoint may still be running",
    "nothing_to_restore": "the files are already as this checkpoint kept them",
    "changed_since_checkpoint": "no file is as the command left it",
    "expected_current_mismatch": "the files changed after the request",
    "unknown_checkpoint": "there is no such checkpoint",
    "not_writable": "the account may not write in the folder",
    "no_room": "there is no room for the files on that machine",
}


class RemoteRefusal(CheckpointRefusal):
    """A checkpoint of another machine could not be made, read or put back."""

    def __init__(self, reason: str, said: str = "") -> None:
        super().__init__(reason)
        self.said = said

    @property
    def why(self) -> str:
        return _WHY.get(self.reason, self.reason) + (f" ({self.said})" if self.said else "")


def remote_root(target: str, cwd: str) -> str:
    """How the checkpoint list names a folder of another machine."""
    return f"ssh://{target}{cwd}"


def split_root(root: object) -> tuple[str, str] | None:
    match = _ROOT.fullmatch(root) if isinstance(root, str) and len(root) <= 4096 else None
    if match is None or posixpath.normpath(match[2]) != match[2]:
        return None
    return match[1], match[2]


def _host_mark(host: Any) -> str:
    """The machine a checkpoint belongs to, as the owner declared it."""
    said = json.dumps([host.target, host.user, host.hostname, host.port])
    return "ssh:" + hashlib.sha256(said.encode()).hexdigest()[:32]


def root_state(root: str, mark: object) -> str:
    """Whether the owner still declares this folder of this machine. Never asks the machine."""
    from .environments.ssh_transport import SshTransport, parse_hosts

    place = split_root(root)
    if place is None:
        return "unconfigured"
    try:
        hosts = parse_hosts(env_json_object("JARVIS_TERMINAL_SSH_HOSTS"))
        host = hosts.get(place[0])
        if host is None or SshTransport(hosts, known_hosts="/unused").resolve_cwd(*place) != place[1]:
            return "unconfigured"
    except (TypeError, ValueError):
        return "unconfigured"
    return "remote" if _host_mark(host) == mark else "changed"


def settled(row: Mapping) -> bool:
    """Whether nothing more happens to a remote checkpoint by itself, so that the owner may clear it.

    A lost connection leaves some unfinished for good, and so does a hub that ended in the middle."""
    if row["status"] == "ready":
        return json.loads(row["remote"]).get("until", 0) < time.time()
    return row["status"] in {"incomplete", "partial", "restore_incomplete"}


def allowed_now(root: str, mark: object) -> bool:
    """The switch, the declared machine and the target's own row all still allow a command there."""
    from .environments.targets import default_targets

    place = split_root(root)
    return (place is not None and env_flag(SSH_FLAG) and env_flag("JARVIS_TERMINAL_TARGETS")
            and root_state(root, mark) == "remote"
            and any(row.name == place[0] and row.backend == "ssh" and row.enabled
                    and "terminal.exec" in row.capabilities for row in default_targets()))


def _pinned_keys(known_hosts: Path, host: Any) -> list[str]:
    """Marks of the host keys the owner pinned for *host*; empty when its lines cannot be told."""
    names = [host.hostname] if host.port == 22 else [f"[{host.hostname}]:{host.port}"]
    found = set()
    try:
        lines = known_hosts.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        fields = line.split()
        if len(fields) < 3 or fields[0].startswith(("#", "@")):
            continue
        for item in fields[0].split(","):
            matches = item in names
            if item.startswith("|1|"):
                try:
                    _, _, salt, said = item.split("|")
                    made = hmac.new(b64decode(salt), names[0].encode(), "sha1").digest()
                    matches = hmac.compare_digest(made, b64decode(said))
                except ValueError:
                    matches = False
            if matches:
                found.add(hashlib.sha256(" ".join(fields[1:3]).encode()).hexdigest()[:32])
    return sorted(found)


# --- which commands, and which of the names in them have no copy ------------------------

_WRAPPERS = {"sudo", "doas", "env", "nice", "nohup", "timeout", "busybox", "ionice", "stdbuf", "time", "xargs"}
_SHELLS = {"sh", "bash", "dash", "ash", "zsh", "ksh"}
_REPLACES = {"unlink", "tee", "patch", "rsync"}
_GIT = {"checkout", "restore", "reset", "clean", "switch", "stash", "rm", "mv", "apply", "am", "merge", "rebase", "pull",
        "revert", "cherry-pick"}


def _direct(argv: Sequence[str]) -> bool:
    if not argv:
        return False
    name = posixpath.basename(argv[0])
    if destructive_argv(argv) or name in _REPLACES:
        return True
    if name in {"sed", "perl", "ruby"}:
        return any(re.match(r"-[A-Za-z]*i|--in-place", item) for item in argv[1:])
    if name == "find":
        return any(item in {"-delete", "-exec", "-execdir", "-ok", "-okdir"} for item in argv)
    if name == "git":
        rest = list(argv[1:])
        while rest and rest[0].startswith("-"):
            del rest[:2 if rest[0] in {"-C", "-c", "--git-dir", "--work-tree"} else 1]
        return bool(rest) and rest[0] in _GIT
    return False


def _among(words: Sequence[str]) -> bool:
    """Whether such a command starts at any of *words*. The first shell reads all that follows it, so one is enough."""
    shell = next((at for at, word in enumerate(words) if posixpath.basename(word) in _SHELLS), len(words))
    return any(_direct(words[at:]) for at in range(len(words))) or replaces_files(words[shell:])


def replaces_files(argv: Sequence[str]) -> bool:
    """``destructive_argv`` and its usual disguises: behind sudo or env, or inside ``sh -c``."""
    if _direct(argv):
        return True
    name = posixpath.basename(argv[0]) if argv else ""
    if name in _WRAPPERS:
        return _among(argv[1:])
    if name in _SHELLS:
        for text in argv[1:]:
            if ">" in text:
                return True
            try:
                words = list(shlex.shlex(text, posix=True, punctuation_chars=True))
            except ValueError:
                return True         # not readable here: keep a copy rather than guess
            if _among(words):
                return True
    return False


def _bare(argv: Sequence[str]) -> Sequence[str]:
    """The command behind sudo, env and the like."""
    if argv and not _direct(argv) and posixpath.basename(argv[0]) in _WRAPPERS:
        return next((argv[at:] for at in range(1, len(argv)) if _direct(argv[at:])), argv)
    return argv


def _named(argv: Sequence[str]) -> list[str]:
    """The paths a direct command changes, as it spells them; for any other shape, none."""
    argv = _bare(argv)
    name = posixpath.basename(argv[0]) if argv else ""
    if name == "dd":
        return [item[3:] for item in argv[1:] if item.startswith("of=")]
    names, options, ended, skip = [], [], False, False
    for at, item in enumerate(argv[1:], start=1):
        if skip:
            skip = False
        elif not ended and item == "--":
            ended = True
        elif not ended and item.startswith("-") and item != "-":
            options.append(item)
            if name in {"mv", "cp", "install"} and item in {"-t", "--target-directory"} and at + 1 < len(argv):
                return [argv[at + 1]]
            skip = item in ({"-e", "-f"} if name == "sed" else {"-s", "--size"} if name == "truncate" else
                            {"-m", "-o", "-g"} if name == "install" else set())
        else:
            names.append(item)
    if name in {"rm", "rmdir", "unlink", "mv", "truncate", "shred", "tee"}:
        return names
    if name in {"cp", "install"}:
        return names[-1:]
    if name == "sed":
        return names if any(item in {"-e", "-f"} or item.startswith(("--expression", "--file")) for item in options) \
            else names[1:]
    return []


def _place(cwd: str, name: str) -> str:
    return posixpath.normpath(posixpath.join(cwd, name))


_LEADING = {"if", "then", "elif", "else", "while", "until", "do", "{", "!"}
_FIND_EVERYTHING = {"-delete", "-depth", "-xdev", "-mount", "-H", "-L", "-P"}


def _pieces(argv: Sequence[str], folder: str) -> list[tuple[str, Sequence[str]]]:
    """The simple commands in *argv*, those of ``sh -c`` too, each with the folder it runs in as far as the text says."""
    while argv and argv[0] in _LEADING:
        argv = argv[1:]
    if argv and posixpath.basename(argv[0]) in _WRAPPERS:
        argv = next((argv[at:] for at in range(1, len(argv))
                     if _direct(argv[at:]) or posixpath.basename(argv[at]) in _SHELLS), argv)
    if not argv or posixpath.basename(argv[0]) not in _SHELLS:
        return [(folder, argv)] if argv else []
    found: list[tuple[str, Sequence[str]]] = []
    for text in argv[1:]:
        lexer = shlex.shlex(text.replace("\n", " ; "), posix=True, punctuation_chars=True)
        lexer.whitespace_split, lexer.commenters = True, ""
        at, words = folder, []
        try:
            for word in [*lexer, ";"]:
                if word.strip("();<>|&"):
                    words.append(word)
                    continue
                if words[:1] == ["cd"] and len(words) == 2:
                    at = _place(at, words[1])
                else:
                    found += _pieces(words, at)
                words = []
        except ValueError:
            continue                    # not readable here
    return found


def takes_the_folder(argv: Sequence[str], cwd: str) -> bool:
    """Whether the command, as it is written, removes or moves the very folder that would be kept."""
    for folder, words in _pieces(argv, cwd):
        name = posixpath.basename(words[0])
        if name == "find":
            options = {item for item in words[1:] if item.startswith("-")}
            if "-delete" not in options or not options <= _FIND_EVERYTHING:
                continue
            # ``find .`` empties the folder it stands in and leaves the folder.
            names = [item for item in words[1:] if not item.startswith("-")
                     and (folder != cwd or posixpath.normpath(item) != ".")]
        elif name in {"rm", "rmdir", "mv"}:
            names = _named(words)[:-1 if name == "mv" else None]
        else:
            continue
        if any((cwd + "/").startswith(_place(folder, item).rstrip("/") + "/") for item in names):
            return True
    return False


# --- one look at a folder ---------------------------------------------------------------

@dataclass
class RemoteTree:
    """The files of one folder as they were at one moment."""

    mark: str                                  # which folder this was: its inode and its real path
    physical: str
    inode: str
    files: dict[str, tuple[str, int, int, bytes]] = field(default_factory=dict)
    owners: dict[str, list[int]] = field(default_factory=dict)      # only where it is not the account's own
    folders: dict[str, list[int]] = field(default_factory=dict)     # mode, user, group
    excluded: set[str] = field(default_factory=set)

    def covers(self, path: str) -> bool:
        return not _under(path, self.excluded)

    def state(self, path: str) -> tuple | None:
        """What is at *path* now; ``None`` when something is there that was not read."""
        if path in self.files:
            return (True, *self.files[path][:3])
        return _ABSENT if self.covers(path) else None


def _under(path: str, prefixes: Iterable[str]) -> bool:
    known = prefixes if isinstance(prefixes, (set, frozenset, dict)) else set(prefixes)
    parts = path.split("/")
    return any("/".join(parts[:count]) in known for count in range(1, len(parts) + 1))


def _suffix_test() -> str:
    def either_case(suffix: str) -> str:
        return "".join(f"[{char}{char.upper()}]" if char.isalpha() else char for char in suffix)

    return " -o ".join(f"-name '*{either_case(suffix)}'" for suffix in sorted(_EXCLUDED_SUFFIXES))


_OPEN = r'''LC_ALL=C; COPYFILE_DISABLE=1; export LC_ALL COPYFILE_DISABLE; umask 077; n=$1
cd -P -- "$2" 2>/dev/null || { echo "$n fail folder_missing" >&2; exit 3; }
p=$(pwd -P); i=$(ls -di . | { read -r a b; echo "$a"; })
'''

# One tar archive for each batch of names; ``find`` hands the names over, so none is ever parsed here.
# GNU tar reads a backslash in a name as an escape, and no list can show one: such a file has no copy.
_CAPTURE = _OPEN + r'''echo "$n root $i $(id -u) $(id -g) $p" >&2
not='n=$1; shift; for f do printf "%s not %s\n" "$n" "$f" >&2; done'
dirs='n=$1; shift; for f do
printf "%s dir %s %s\n" "$n" "$(ls -ldn "$f" | { read -r a b c d e; echo "$a $c $d"; })" "$f" >&2
[ -r "$f" ] && [ -x "$f" ] || printf "%s not %s\n" "$n" "$f" >&2; done'
keep='n=$1; shift; for f do shift; if [ -r "$f" ] && case $f in *\\*) false ;; esac; then set -- "$@" "$f"; else printf "%s not %s\n" "$n" "$f" >&2; fi; done
[ $# -gt 0 ] || exit 0; tar -cf - "$@" 2>/dev/null; [ $? -le 1 ] || printf "%s fail tar\n" "$n" >&2
printf "%s kept %s\n" "$n" "$#" >&2'
find . \( -type d -name '@STAGE@*' -prune \) \
 -o \( -type d \( @DIRS@ \) -prune -exec sh -c "$not" sh "$n" {} + \) \
 -o \( -type d -exec sh -c "$dirs" sh "$n" {} + \) \
 -o \( -type f -links 1 -size -@BLOCKS@ ! \( @SUFFIXES@ \) -exec sh -c "$keep" sh "$n" {} + \) \
 -o -exec sh -c "$not" sh "$n" {} +
echo "$n end $?" >&2
'''.replace("@STAGE@", _STAGE).replace("@BLOCKS@", str(MAX_CAPTURE_BYTES // 512 + 1)).replace(
    "@DIRS@", " -o ".join(f"-name '{name}'" for name in sorted(_EXCLUDED_DIRS))).replace("@SUFFIXES@", _suffix_test())

_SAME = _OPEN + r'''d=@STAGE@$n
[ "$i" = "$3" ] && [ "$p" = "$4" ] || { echo "$n fail root_changed" >&2; exit 3; }
'''.replace("@STAGE@", _STAGE)

_UPLOAD = _SAME + r'''mkdir "$d" || { echo "$n fail not_writable" >&2; exit 3; }
if (cd "$d" && tar -xof -) 2>/dev/null; then echo "$n staged" >&2; else rm -rf "./$d"; echo "$n fail no_room" >&2; fi
'''

_DISCARD = _SAME + r'''rm -rf "./$d"; echo "$n gone" >&2
'''

# Each file is compared, byte for byte, with the copy of what it should be, and then moved into place.
_APPLY = _SAME + r'''trap 'rm -rf "./$d"' EXIT; trap 'exit 4' HUP INT PIPE TERM
real() { case $1 in */*) u=${1%/*} ;; *) u= ;; esac
w=$(cd -P "./$u" 2>/dev/null && pwd -P) && [ "$w" = "${p%/}${u:+/$u}" ]; }
none() { [ ! -e "$1" ] && [ ! -L "$1" ]; }
same() { [ -f "$2" ] && [ ! -L "$2" ] && [ -n "$(find "$2" -prune -type f -links 1 -perm "$3")" ] && cmp -s "$1" "$2"; }
own() { [ "$1" = - ] || chown "$1" "$2" 2>/dev/null || echo "$n owner $k" >&2; }
while read -r k op was now who && IFS= read -r f; do
t=./$f; why=
real "$f" || { echo "$n left $k path_changed" >&2; continue; }
case $op in
mkdir) if none "$t"; then mkdir "$t" || why=not_writable; elif [ ! -d "$t" ] || [ -L "$t" ]; then why=path_changed; fi ;;
mode) if [ -d "$t" ] && [ ! -L "$t" ]; then own "$who" "$t"; chmod "$now" "$t"; fi ;;
rmdir) rmdir "$t" 2>/dev/null ;;
del) if same "$d/e$k" "$t" "$was"; then rm -f "$t" || why=not_writable; else why=changed_since_plan; fi ;;
put) if same "$d/e$k" "$t" "$was"; then own "$who" "$d/p$k"
chmod "$now" "$d/p$k" && mv -f "$d/p$k" "$t" || why=not_writable; else why=changed_since_plan; fi ;;
new) if none "$t"; then own "$who" "$d/p$k"; chmod "$now" "$d/p$k"
ln "$d/p$k" "$t" 2>/dev/null || { none "$t" && mv "$d/p$k" "$t"; } || why=not_writable; else why=changed_since_plan; fi ;;
esac
[ -z "$why" ] || echo "$n left $k $why" >&2
done < "$d/list"
rm -rf "./$d"; echo "$n end" >&2
'''


async def _ask(transport: Any, target: str, script: str, *args: str, nonce: str | None = None,
               stdin: bytes | None = None, max_stdout: int = 0) -> tuple[bytes, list[str]]:
    """Run one of the fixed scripts above; its marked lines, without the mark."""
    nonce = nonce or secrets.token_hex(16)
    said = await transport.exchange(target, ["sh", "-c", script, "sh", nonce, *args], stdin=stdin,
                                    timeout=EXCHANGE_SECONDS, max_stdout=max_stdout)
    lines, noise = [], []
    for line in said.get("stderr", b"").decode("utf-8", "replace").splitlines():
        (lines.append(line[len(nonce) + 1:]) if line.startswith(nonce + " ") else noise.append(line))
    for line in lines:
        if line.startswith("fail "):
            raise RemoteRefusal(line[5:][:64] if line[5:] != "tar" else "remote_changed_during_capture")
    if said.get("reason"):
        reason = "scope_byte_limit" if said["reason"] == "output_too_large" else said["reason"]
        heard = "; ".join(item.strip() for item in noise if item.strip())[-200:] if reason == "ssh_error" else ""
        raise RemoteRefusal(reason, said.get("detail") or heard)
    return said.get("stdout", b""), lines


def _relative(name: str) -> str | None:
    """A name from the other machine as a plain relative path, or nothing."""
    text = name[2:] if name.startswith("./") else name
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return text if _canonical_selection([text]) and not any(0x7F <= ord(char) <= 0x9F for char in text) else None


def _unprintable(name: str) -> str:
    """How a name that no list can show is counted among what has no copy."""
    return ascii(name.removeprefix("./"))[1:-1].replace("\\", "?")[:512]


def _mode(text: str) -> int | None:
    """``drwxr-xr-x`` as a number."""
    if re.fullmatch(r"[-dl][-r][-w][-xsS][-r][-w][-xsS][-r][-w][-xtT].?", text) is None:
        return None
    bits = 0
    for at, char in enumerate(text[1:10]):
        if char in "rwxst":
            bits |= 1 << (8 - at)
        if char in "sStT":
            bits |= (0o4000, 0o2000, 0o1000)[at // 3]
    return bits


def _read(archive: bytes, lines: list[str], known: set[str]) -> RemoteTree:
    invalid = RemoteRefusal("remote_capture_invalid")
    roots = [line.split(" ", 4) for line in lines if line.startswith("root ")]
    if len(roots) != 1 or len(roots[0]) != 5 or not all(item.isdecimal() for item in roots[0][1:4]) \
            or not roots[0][4].startswith("/") or not any(line.startswith("end ") for line in lines):
        raise invalid
    _, inode, uid, gid, physical = roots[0]
    tree = RemoteTree(mark=f"folder:{inode}:{hashlib.sha256(physical.encode()).hexdigest()[:24]}",
                      physical=physical, inode=inode)
    kept = 0
    for line in lines:
        word, _, rest = line.partition(" ")
        if word == "kept" and rest.isdecimal():
            kept += int(rest)
        elif word == "not":
            tree.excluded.add(_relative(rest) or _unprintable(rest))
        elif word == "dir":
            mode, user, group, name = (rest.split(" ", 3) + [""] * 4)[:4]
            path, bits = _relative(name), _mode(mode)
            if path is not None and bits is not None and user.isdecimal() and group.isdecimal():
                tree.folders[path] = [bits, int(user), int(group)]
    if kept > MAX_SCOPE_FILES or len(tree.folders) > MAX_SCOPE_FILES or len(tree.excluded) > 2 * MAX_SCOPE_FILES:
        raise RemoteRefusal("scope_file_limit")
    seen = total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:", ignore_zeros=True) as members:
            for member in members if archive else ():
                seen += 1
                rel = _relative(member.name)
                stream = members.extractfile(member) if member.isreg() else None
                data = stream.read(MAX_CAPTURE_BYTES + 1) if stream is not None else None
                if rel is None or data is None or len(data) > MAX_CAPTURE_BYTES or len(data) != member.size:
                    tree.excluded.add(rel or _unprintable(member.name))
                    continue
                if rel in tree.files:
                    raise invalid
                if (rel.count("/") >= MAX_SCOPE_DEPTH or any(looks_secret_name(part) for part in rel.split("/"))
                        or (rel not in known and b"\x00" in data[:4096])):
                    tree.excluded.add(rel)
                    continue
                total += len(data)
                tree.files[rel] = (hashlib.sha256(data).hexdigest(), len(data), member.mode & 0o7777, data)
                if (member.uid, member.gid) != (int(uid), int(gid)):
                    tree.owners[rel] = [member.uid, member.gid]
    except (tarfile.TarError, EOFError, ValueError) as exc:
        if archive:
            raise invalid from exc
    if seen != kept:            # the shell counted what it handed to tar: nothing was lost on the way
        raise RemoteRefusal("remote_changed_during_capture")
    if total > MAX_SCOPE_BYTES:
        raise RemoteRefusal("scope_byte_limit")
    return tree


async def capture(transport: Any, target: str, cwd: str, *, known: Iterable[str] = ()) -> RemoteTree:
    """Read the folder. A file of *known* counts also when it is no longer text."""
    if cwd.rstrip("/") == "":
        raise RemoteRefusal("scope_too_broad")
    for again in (True, False):
        try:
            archive, lines = await _ask(transport, target, _CAPTURE, cwd, max_stdout=_MAX_ARCHIVE)
            return await asyncio.to_thread(_read, archive, lines, set(known))
        except RemoteRefusal as exc:
            if exc.reason != "remote_changed_during_capture" or not again:
                raise
    raise RemoteRefusal("remote_changed_during_capture")


# --- the rows ---------------------------------------------------------------------------

class RemoteCheckpointHistory(FileCheckpointHistory):
    """Folders of other machines in the one index of checkpoints.

    No lock of the store is held while the other machine is asked: a slow line must not hold
    up what is done to files here."""

    def __init__(self, snapshots: SnapshotStore, transport: Any = None) -> None:
        super().__init__(snapshots, FileScope([snapshots.directory]))
        self._transport = transport

    @property
    def transport(self) -> Any:
        if self._transport is None:
            from .environments.ssh_transport import SshTransport

            try:
                self._transport = SshTransport.from_env()
            except (OSError, ValueError) as exc:
                raise RemoteRefusal("ssh_transport_unavailable") from exc
        return self._transport

    def _label(self, root: str, rel: str) -> Path:
        """A name for the record of a copy. No file is ever at it, and it opens nothing."""
        key = hashlib.sha256(root.encode()).hexdigest()[:32]
        return self.snapshots.directory / "other-machines" / key / hashlib.sha256(rel.encode()).hexdigest()

    def _keep(self, db: sqlite3.Connection, group_id: str, root: str, states: Mapping[str, tuple | None]) -> None:
        """The rows of *group_id* with a copy of each file; ``None`` for one that was not there."""
        self._require_room(db, len(states))
        before = dict(db.execute("""SELECT path, pre_ref FROM group_files WHERE pre_ref IS NOT NULL AND group_id=(
            SELECT id FROM groups WHERE root=? AND id<>? ORDER BY created_at DESC LIMIT 1)""",
            (root, group_id)).fetchall())
        for rel, state in states.items():
            ref = None
            if state is not None:
                label = self._label(root, rel)
                ref = (self._kept_copy(before.get(rel), label, state[3], state[2])
                       or self._take_checkpoint(label, existed=True, data=state[3], mode=state[2])).ref
            db.execute("INSERT INTO group_files (group_id, path, pre_ref, pre_existed) VALUES (?, ?, ?, ?)",
                       (group_id, rel, ref, int(state is not None)))

    def _facts(self, host: Any, tree: RemoteTree, **more: Any) -> dict:
        return {"keys": _pinned_keys(self.transport._known_hosts, host), "physical": tree.physical,
                "inode": tree.inode, "owners": tree.owners, "folders": tree.folders, "compared": False, **more}

    def begin(self, host: Any, root: str, tree: RemoteTree, *, source_kind: str, source_key: str,
              argv_sha256: str, until: float) -> dict:
        """Keep *tree* as what the folder was before a command that has not started."""
        group_id, run_id, now = secrets.token_hex(16), secrets.token_hex(16), time.time()
        with _locked(self.snapshots.directory), self._connection() as db:
            others = []
            for ident, other, facts in db.execute(
                    "SELECT id, root, remote FROM groups WHERE remote IS NOT NULL AND status='ready'"):
                if json.loads(facts).get("until", 0) > now and (
                        (other + "/").startswith(root.rstrip("/") + "/") or (root + "/").startswith(other.rstrip("/") + "/")):
                    others.append((ident,))
            db.executemany("UPDATE groups SET note='non_composable_overlap' WHERE id=?", others)
            db.execute("""INSERT INTO groups (id, root, root_dev, root_ino, source_kind, source_key, status,
                created_at, excluded, note, remote) VALUES (?, ?, ?, ?, ?, ?, 'ready', ?, ?, ?, ?)""",
                (group_id, root, _host_mark(host), tree.mark, source_kind, source_key, now, len(tree.excluded),
                 "non_composable_overlap" if others else None, json.dumps(self._facts(host, tree, until=until))))
            self._keep(db, group_id, root, tree.files)
            db.executemany("INSERT INTO group_exclusions (group_id, path) VALUES (?, ?)",
                           [(group_id, path) for path in sorted(tree.excluded)])
            db.execute("""INSERT INTO group_runs (id, group_id, target, argv_sha256, status, started_at)
                VALUES (?, ?, ?, ?, 'ready', ?)""", (run_id, group_id, host.target, argv_sha256, now))
            db.commit()             # one transaction: a checkpoint that is listed is whole
        return {"id": group_id, "run_id": run_id, "covered": len(tree.files), "excluded": len(tree.excluded)}

    def finish(self, group: Mapping, before: RemoteTree, after: RemoteTree, *, ended: bool) -> dict:
        """Record what the folder was after the command. *ended* is false when that is only believed."""
        ident, run_id = group["id"], group["run_id"]
        outside = before.excluded
        counts = {"modified": 0, "created": 0, "deleted": 0}
        unread: list[str] = []
        if after.mark != before.mark:
            raise RemoteRefusal("root_changed")
        with _locked(self.snapshots.directory), self._connection() as db:
            self._require_room(db, len(set(after.files) - set(before.files)))
            for rel in sorted({*before.files, *after.files}):
                if rel not in before.files and _under(rel, outside):
                    continue
                was = (True, *before.files[rel][:3]) if rel in before.files else _ABSENT
                now = after.state(rel)
                if now is None:             # it is there and was not read: known to nobody
                    unread.append(rel)
                    db.execute("UPDATE group_files SET change_kind='unknown' WHERE group_id=? AND path=?", (ident, rel))
                    continue
                kind = ("unchanged" if now == was else "deleted" if not now[0] else
                        "modified" if was[0] else "created")
                if kind in counts:
                    counts[kind] += 1
                self._put_blob(after.files[rel][3] if now[0] else b"")
                db.execute("""INSERT INTO group_files (group_id, path, pre_existed, post_existed, post_sha, post_size,
                    post_mode, change_kind) VALUES (?, ?, 0, ?, ?, ?, ?, ?) ON CONFLICT (group_id, path) DO UPDATE SET
                    post_existed=excluded.post_existed, post_sha=excluded.post_sha, post_size=excluded.post_size,
                    post_mode=excluded.post_mode, change_kind=excluded.change_kind""",
                    (ident, rel, int(now[0]), *now[1:], kind))
            db.executemany("INSERT OR IGNORE INTO group_exclusions (group_id, path) VALUES (?, ?)",
                           [(ident, path) for path in sorted(after.excluded)])
            excluded = db.execute("SELECT COUNT(*) FROM group_exclusions WHERE group_id=?", (ident,)).fetchone()[0]
            facts = json.loads(db.execute("SELECT remote FROM groups WHERE id=?", (ident,)).fetchone()[0])
            facts.update(compared=True, folders_after=after.folders)
            db.execute("""UPDATE groups SET status='finished', excluded=?, finished_at=?, remote=?,
                note=COALESCE(note, ?) WHERE id=?""",
                (excluded, time.time(), json.dumps(facts), None if ended else "end_not_seen", ident))
            db.execute("UPDATE group_runs SET status='finished', finished_at=? WHERE id=?", (time.time(), run_id))
            db.commit()
        return {"id": ident, "status": "finished", **counts, "excluded": excluded,
                **({"not_read": unread[:MAX_NAMED_SKIPS]} if unread else {}),
                **({} if ended else {"end": "not_seen"})}

    # -- reading them back ---------------------------------------------------------------

    def _load(self, group_id: str) -> tuple[dict, dict, list[dict], set[str]] | None:
        if not self._db.exists():
            return None
        with _locked(self.snapshots.directory), self._connection() as db:
            row = self._group_row(db, group_id)
            if row is None or not row["remote"] or row["status"] == "no_process":
                return None
            files = [dict(item) for item in db.execute(
                "SELECT * FROM group_files WHERE group_id=? ORDER BY path", (group_id,))]
            left_out = {path for (path,) in db.execute(
                "SELECT path FROM group_exclusions WHERE group_id=?", (group_id,))}
        return row, json.loads(row["remote"]), files, left_out

    def _host(self, row: Mapping, facts: Mapping) -> tuple[Any, str]:
        """The declared machine of a checkpoint, while it is still the one the copies came from."""
        target, cwd = split_root(row["root"]) or ("", "")
        host = self.transport.host_for(target)
        if (host is None or _host_mark(host) != row["root_dev"] or not allowed_now(row["root"], row["root_dev"])
                or self.transport.resolve_cwd(target, cwd) != cwd):
            raise RemoteRefusal("remote_target_not_allowed")
        keys = _pinned_keys(self.transport._known_hosts, host)
        if facts["keys"] and keys and not set(keys) & set(facts["keys"]):
            raise RemoteRefusal("remote_host_key_changed")
        return host, cwd

    def _look(self, group_id: str) -> tuple[dict, dict, list[dict], set[str], Any, RemoteTree]:
        """The rows of a checkpoint and the folder as it is now. Runs off the event loop."""
        loaded = self._load(group_id)
        if loaded is None:
            raise RemoteRefusal("unknown_checkpoint")
        row, facts, files, left_out = loaded
        if row["status"] == "ready" and facts.get("until", 0) > time.time():
            raise RemoteRefusal("command_still_running")
        host, cwd = self._host(row, facts)
        tree = asyncio.run(capture(self.transport, host.target, cwd, known=[item["path"] for item in files]))
        if tree.mark != row["root_ino"]:
            raise RemoteRefusal("root_changed")
        return row, facts, files, left_out, host, tree

    def _compare(self, row: dict, facts: dict, files: list[dict], left_out: set[str], tree: RemoteTree,
                 paths: Sequence[str] | None, force: bool) -> dict:
        """What a restore would do now. The answer rests on the files as they are, not on a status."""
        root, sure = row["root"], facts["compared"] and row["note"] is None
        items: list[dict] = []
        known = {item["path"] for item in files}
        for item in files:
            rel = item["path"]
            snap = self.load_snapshot(item["pre_ref"]) if item["pre_ref"] else None
            kept = not item["pre_existed"] or (snap is not None and snap.path == str(self._label(root, rel)))
            before = (True, snap.blob_sha, snap.size, snap.mode) if snap is not None else _ABSENT
            after = self._entry_post(item) if item["post_existed"] is not None else None
            now = tree.state(rel)
            if kept and now == before:
                continue
            if after is not None and after == before and sure:
                continue                                    # the command left it alone: somebody else's change
            change = ("created" if not before[0] else "deleted" if now == _ABSENT else "modified")
            if not kept:
                reason = "snapshot_changed"
            elif now is None:
                reason = "cannot_be_read_now"
            elif row["note"] == "non_composable_overlap":
                reason = "overlapping_commands"
            elif after is None:
                reason = "not_seen_after_the_command"
            else:
                reason = "ready" if now == after and after != before else "changed_since_checkpoint"
            if force and reason not in {"snapshot_changed", "cannot_be_read_now"}:
                reason = "ready"
            items.append({"path": rel, "change": change, "reason": reason})
        if not sure:
            for rel in sorted(set(tree.files) - known):
                if not _under(rel, left_out):               # removed only when the owner names it
                    named = force and paths is not None and rel in paths
                    items.append({"path": rel, "change": "created", "reason": "ready" if named else "new_since_checkpoint"})
        if paths is not None:
            by_path = {item["path"]: item for item in items}
            if not _canonical_selection(paths):
                raise RemoteRefusal("invalid_selection")
            if any(path not in by_path for path in paths):
                raise RemoteRefusal("unknown_or_restored_path")
            items = [by_path[path] for path in paths]
        ready = [item for item in items if item["reason"] == "ready"]
        needed = {"/".join(parts[:count]) for item in ready if item["change"] != "created"
                  for parts in [item["path"].split("/")] for count in range(1, len(parts))}
        later = facts.get("folders_after")
        if paths is None:
            needed |= {name for name in facts["folders"] if later is not None and name not in later}
        added = sorted(name for name in needed if name not in tree.folders and tree.covers(name))
        removed = sorted((name for name in tree.folders if paths is None and later is not None and name in later
                          and name not in facts["folders"]), reverse=True)
        return {"ok": True, "id": row["id"], "root": root, "target": split_root(root)[0],
                "eligible": len(ready) + len(added) + len(removed), "skipped": len(items) - len(ready),
                "excluded": row["excluded"], "paths": items, "folders_added": added, "folders_removed": removed,
                **({"current": {item["path"]: list(tree.state(item["path"])) for item in ready}} if force else {}),
                "remaining": len(items), "requires_authority": True,
                "coverage": "scoped_observation_not_command_causality"}

    def plan_group_restore(self, group_id: str, *, paths: Sequence[str] | None = None, force: bool = False) -> dict:
        """Ask the other machine what is there now, and say what a restore would change. Writes nothing."""
        if type(force) is not bool:
            return {"ok": False, "reason": "invalid_force"}
        try:
            row, facts, files, left_out, _host, tree = self._look(group_id)
            plan = self._compare(row, facts, files, left_out, tree, paths, force)
        except RemoteRefusal as exc:
            return {"ok": False, "reason": exc.reason, "detail": f"Nothing was changed: {exc.why}."}
        if not plan["paths"] and not plan["eligible"]:
            return {"ok": False, "reason": "nothing_to_restore",
                    "detail": "The files are already as this checkpoint kept them."}
        return plan

    def diff_group(self, group_id: str, *, max_bytes: int = 65536) -> dict:
        """What the command changed, from the copies here; the other machine is not asked."""
        loaded = self._load(group_id)
        if loaded is None:
            return {"ok": False, "reason": "unknown_checkpoint"}
        if not loaded[1]["compared"]:
            return {"ok": False, "reason": "not_seen_after_the_command",
                    "detail": "The files could not be read after the command. `restore ID` shows what differs now."}
        with _locked(self.snapshots.directory), self._connection() as db:
            return self._render_group_diff(db, loaded[0], min(max(max_bytes, 1), 65536))

    # -- putting them back ---------------------------------------------------------------

    @staticmethod
    def _parcel(steps: list[tuple], contents: Mapping[str, bytes]) -> bytes:
        """The list of steps and the bytes they need, as one archive with names of our own."""
        text = "".join(f"{at} {op} {was:04o} {now:04o} {who}\n{path}\n"
                       for at, (op, path, was, now, who) in enumerate(steps))
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            for name, data in {"list": text.encode("utf-8"), **contents}.items():
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(data), 0o600
                archive.addfile(info, io.BytesIO(data))
        return packed.getvalue()

    def _steps(self, row: dict, facts: dict, files: Mapping[str, dict], plan: dict,
               tree: RemoteTree) -> tuple[list[tuple], dict[str, bytes], dict[str, tuple | None]]:
        """The steps, their bytes, and what each file is to be."""
        def owner(entry: Sequence[int] | None) -> str:
            return f"{entry[0]}:{entry[1]}" if entry else "-"

        steps: list[tuple] = []
        contents: dict[str, bytes] = {}
        wanted: dict[str, tuple | None] = {}
        # What goes comes first: a file may have to come back where a folder is now, and the other way round.
        ready = [item for item in plan["paths"] if item["reason"] == "ready"]
        for item in [*(item for item in ready if item["change"] == "created"), None,
                     *(item for item in ready if item["change"] != "created")]:
            if item is None:
                steps += [("rmdir", name, 0, 0, "-") for name in plan["folders_removed"]]
                steps += [("mkdir", name, 0, 0, "-") for name in plan["folders_added"]]
                continue
            rel, stored = item["path"], files.get(item["path"])
            snap = self.load_snapshot(stored["pre_ref"]) if stored and stored["pre_ref"] else None
            data = self._blob_bytes(snap.blob_sha, snap.size) if snap else None
            if snap is not None and data is None:
                raise RemoteRefusal("snapshot_changed")
            here = tree.files.get(rel)
            at = len(steps)
            if here is not None:
                contents[f"e{at}"] = here[3]
            if data is not None:
                contents[f"p{at}"] = data
            wanted[rel] = None if snap is None else (snap.blob_sha, snap.size, snap.mode, data)
            steps.append(("del" if data is None else "put" if here is not None else "new", rel,
                          here[2] if here else 0, snap.mode if snap else 0, owner(facts["owners"].get(rel))))
        for name in reversed(plan["folders_added"]):
            kept = facts["folders"].get(name)
            steps.append(("mode", name, 0, kept[0] if kept else 0o700, owner(kept[1:]) if kept else "-"))
        return steps, contents, wanted

    def _begin_undo(self, row: dict, facts: dict, plan: dict, tree: RemoteTree,
                    wanted: Mapping[str, tuple | None], staged: list[str]) -> str:
        """Keep what the restore is about to replace, so that the restore can be undone too."""
        ident, now = secrets.token_hex(16), time.time()
        folders = {name: tree.folders[name] for name in tree.folders}
        after = {name: value for name, value in folders.items() if name not in plan["folders_removed"]}
        after.update({name: facts["folders"].get(name, [0o700, 0, 0]) for name in plan["folders_added"]})
        with _locked(self.snapshots.directory), self._connection() as db:
            db.execute("""INSERT INTO groups (id, root, root_dev, root_ino, source_kind, source_key, status, created_at,
                finished_at, remote) VALUES (?, ?, ?, ?, 'remote_restore', ?, 'finished', ?, ?, ?)""",
                (ident, row["root"], row["root_dev"], row["root_ino"], row["id"], now, now, json.dumps(
                    {**facts, "owners": {rel: tree.owners[rel] for rel in wanted if rel in tree.owners},
                     "folders": folders, "folders_after": after, "compared": True, "until": 0, "staged": []})))
            self._keep(db, ident, row["root"], {rel: tree.files.get(rel) for rel in wanted})
            for rel, state in wanted.items():
                self._put_blob(state[3] if state else b"")
                db.execute("""UPDATE group_files SET post_existed=?, post_sha=?, post_size=?, post_mode=?, change_kind=?
                    WHERE group_id=? AND path=?""",
                    (*((1, *state[:3]) if state else (0, *_ABSENT[1:])),
                     "deleted" if state is None else "modified" if rel in tree.files else "created", ident, rel))
            db.execute("UPDATE groups SET status='restore_incomplete', undo_group_id=?, remote=? WHERE id=?",
                       (ident, json.dumps({**facts, "staged": staged}), row["id"]))
            db.commit()
        return ident

    def _drop_undo(self, row: dict, facts: dict, ident: str, staged: list[str]) -> None:
        with _locked(self.snapshots.directory), self._connection() as db:
            db.execute("DELETE FROM group_files WHERE group_id=?", (ident,))
            db.execute("DELETE FROM groups WHERE id=?", (ident,))
            db.execute("UPDATE groups SET status=?, undo_group_id=?, remote=? WHERE id=?",
                       (row["status"], row["undo_group_id"], json.dumps({**facts, "staged": staged}), row["id"]))
            db.commit()

    def restore_group(self, group_id: str, *, paths: Sequence[str] | None = None, force: bool = False,
                      expected_current: Mapping[str, object] | None = None,
                      effect_check: Callable[[], bool] | None = None) -> dict:
        """Put the files back on the other machine. The caller holds the approval."""
        try:
            row, facts, files, left_out, host, tree = self._look(group_id)
            plan = self._compare(row, facts, files, left_out, tree, paths, force)
            if force and (type(expected_current) is not dict or expected_current != plan["current"]):
                raise RemoteRefusal("expected_current_mismatch")
            if not plan["eligible"]:
                raise RemoteRefusal("changed_since_checkpoint" if plan["paths"] else "nothing_to_restore")
            steps, contents, wanted = self._steps(row, facts, {item["path"]: item for item in files}, plan, tree)
            cwd, nonce = split_root(row["root"])[1], secrets.token_hex(16)
            place = (cwd, tree.inode, tree.physical)
            for old in facts.get("staged", []):         # what an earlier try left there when its line broke
                asyncio.run(_ask(self.transport, host.target, _DISCARD, *place, nonce=old))
            undo = self._begin_undo(row, facts, plan, tree, wanted, [nonce])
        except CheckpointRefusal as exc:
            return {"ok": False, "reason": exc.reason,
                    "detail": f"Nothing was changed: {getattr(exc, 'why', exc.reason)}."}

        def stop(reason: str, why: str, *, clean: bool = True) -> dict:
            left = {}
            if clean:
                try:
                    asyncio.run(_ask(self.transport, host.target, _DISCARD, *place, nonce=nonce))
                except RemoteRefusal:
                    left = {"left_behind": f"{cwd}/{_STAGE}{nonce}"}
            self._drop_undo(row, facts, undo, [nonce] if left else [])
            return {"ok": False, "reason": reason, "detail": f"Nothing was changed: {why}.", "restored": 0, **left}

        try:
            _out, lines = asyncio.run(_ask(self.transport, host.target, _UPLOAD, *place, nonce=nonce,
                                           stdin=self._parcel(steps, contents)))
            if "staged" not in lines:
                raise RemoteRefusal("remote_capture_invalid")
        except RemoteRefusal as exc:
            return stop(exc.reason, exc.why)
        # The copies are over there, beside the files, and nothing is changed yet: this is the last moment.
        try:
            permitted = effect_check is None or effect_check() is True
        except Exception:
            permitted = False
        if not permitted or not allowed_now(row["root"], row["root_dev"]):
            return stop("effect_check_failed", "what allowed it was taken back")
        lines, broken = [], None
        try:
            _out, lines = asyncio.run(_ask(self.transport, host.target, _APPLY, *place, nonce=nonce))
            if "end" not in lines:
                broken = RemoteRefusal("remote_capture_invalid")
        except RemoteRefusal as exc:
            broken = exc
        # Whatever was said, or not said: only the files themselves tell what is back.
        try:
            if broken:                  # it may still be at work over there; without its copies it cannot go on
                asyncio.run(_ask(self.transport, host.target, _DISCARD, *place, nonce=nonce))
            now = asyncio.run(capture(self.transport, host.target, cwd, known=wanted))
            if now.mark != tree.mark:
                raise RemoteRefusal("root_changed")
        except RemoteRefusal as exc:
            return {"ok": False, "reason": "effect_state_incomplete", "undo_group_id": undo, "restored": None,
                    "detail": (f"It is not known how much was put back: {(broken or exc).why}. Ask for the same restore "
                               "again: it looks at each file first and does only what is missing.")}
        told = {int(parts[1]): parts[2] for parts in (line.split(" ", 2) for line in lines)
                if len(parts) == 3 and parts[0] == "left" and parts[1].isdecimal()}
        left = [{"path": item["path"], "reason": item["reason"]} for item in plan["paths"] if item["reason"] != "ready"]
        restored = []
        for at, (_op, rel, *_rest) in enumerate(steps):
            if rel in wanted and _op in {"del", "put", "new"}:
                state = wanted[rel]
                if now.state(rel) == ((True, *state[:3]) if state else _ABSENT):
                    restored.append(rel)
                else:
                    left.append({"path": rel, "reason": told.get(at, "not_restored")})
        added = [name for name in plan["folders_added"] if name in now.folders]
        removed = [name for name in plan["folders_removed"] if name not in now.folders]
        if not restored and not added and not removed:
            answer = stop(left[0]["reason"] if left else "not_restored", (broken.why if broken else
                          "each file is no longer what the request showed, or could not be written"), clean=False)
            return {**answer, "skipped": len(left), "skipped_paths": left[:MAX_NAMED_SKIPS]}
        complete = not left and len(added) == len(plan["folders_added"]) and not row["excluded"]
        with _locked(self.snapshots.directory), self._connection() as db:
            db.executemany("UPDATE group_files SET restore_status='restored' WHERE group_id=? AND path=?",
                           [(row["id"], rel) for rel in restored])
            db.execute("UPDATE groups SET status=?, remote=? WHERE id=?",
                       ("restored" if not left and paths is None else "partial",
                        json.dumps({**facts, "staged": []}), row["id"]))
            db.commit()
        owners = [steps[int(line[6:])][1] for line in lines
                  if line.startswith("owner ") and line[6:].isdecimal() and int(line[6:]) < len(steps)]
        return {"ok": True, "status": "restored" if complete else "partial", "target": host.target,
                "restored": len(restored), "folders_added": added, "folders_removed": removed,
                "skipped": len(left), "skipped_paths": left[:MAX_NAMED_SKIPS], "excluded": row["excluded"],
                "remaining": len(left), "complete": complete, "undo_group_id": undo,
                **({"owner_not_restored": owners[:MAX_NAMED_SKIPS]} if owners else {})}


# --- around one command -----------------------------------------------------------------

async def run_kept(transport: Any, host: Any, argv: Sequence[str], cwd: str, *, seconds: int, argv_sha256: str,
                   source: tuple[str, str], current: Callable[[], bool],
                   run: Callable[[], Awaitable[dict]]) -> dict:
    """*run* with the files of *cwd* kept before it and compared after it; without a copy it does not run."""
    def refused(reason: str, detail: str, **more: Any) -> dict:
        return {"ok": False, "reason": reason, "detail": f"Nothing ran: {detail}", "argv_sha256": argv_sha256, **more}

    own_folder = ("the command removes or moves the folder it runs in, so there would be no place to put the files back. "
                  "Run it from the folder above.")
    if takes_the_folder(argv, cwd):
        return refused("terminal_checkpoint_unavailable", own_folder)
    try:
        before = await capture(transport, host.target, cwd)
        if takes_the_folder(argv, before.physical):         # *cwd* is a link, and the command names what it points to
            return refused("terminal_checkpoint_unavailable", own_folder)
        history = RemoteCheckpointHistory(SnapshotStore(), transport)
        group = await asyncio.to_thread(
            history.begin, host, remote_root(host.target, cwd), before, source_kind=source[0], source_key=source[1],
            argv_sha256=argv_sha256, until=time.time() + seconds + 3 * EXCHANGE_SECONDS)
    except RemoteRefusal as exc:
        if exc.reason not in _WHY:              # the wire's own refusal, as the command would have met it
            return refused(exc.reason, exc.why + ".")
        return refused("terminal_checkpoint_unavailable",
                       f"its files could not be kept first: {exc.why}. Choose a smaller folder with `cwd`, or the owner "
                       "turns checkpoints of commands off (NERVA_TERMINAL_CHECKPOINTS).")
    except CheckpointRefusal as exc:
        full = exc.reason == "checkpoint_store_full"
        return ({"ok": False, "reason": exc.reason, "detail": _NO_ROOM, "argv_sha256": argv_sha256} if full else
                refused("terminal_checkpoint_unavailable", f"its files could not be kept first ({exc.reason})."))
    except (OSError, sqlite3.Error) as exc:
        logger.warning("a remote checkpoint could not be written (%s)", type(exc).__name__)
        return refused("terminal_checkpoint_unavailable", "the checkpoint store on this computer could not be written.")

    async def close(reason: str, *, ran: bool) -> dict:
        mark = history.mark_scope_incomplete if ran else history.mark_scope_no_process
        await asyncio.to_thread(mark, group["id"], reason=reason, run_id=group["run_id"])
        return {"id": group["id"], "status": "incomplete" if ran else "no_process"}

    # Reading a folder over the line is slow: what allowed the command must still hold.
    if not current():
        return refused("terminal_dispatch_revoked", "what allowed it was taken back while its files were being kept.",
                       checkpoint=await close("dispatch_revoked", ran=False))
    try:
        result = await run()
    except BaseException:
        await asyncio.shield(close("command_not_followed", ran=True))
        raise
    if "exit_code" not in result:
        return {**result, "checkpoint": await close(str(result.get("reason", "not_started")), ran=False)}
    ended = result.get("reason") not in {"timeout", "ssh_error"}
    try:
        after = await capture(transport, host.target, cwd, known=before.files)
        checkpoint = await asyncio.to_thread(history.finish, group, before, after, ended=ended)
        if not ended:
            checkpoint["detail"] = ("The end of the command was not seen, so it may still change files. `restore ID` compares "
                                    "each file first.")
    except asyncio.CancelledError:
        await asyncio.shield(close("postscan_cancelled", ran=True))
        raise
    except (CheckpointRefusal, OSError, sqlite3.Error) as exc:
        why = exc.why if isinstance(exc, RemoteRefusal) else getattr(exc, "reason", type(exc).__name__)
        gone = getattr(exc, "reason", "") in {"folder_missing", "root_changed"}
        checkpoint = {**await close("postscan_failed", ran=True), "detail": (
            f"The files are kept as they were before, but could not be read after the command: {why}. " + (
                "A restore needs that same folder and is refused without it." if gone else
                "`restore ID` shows what differs, and `restore ID --force` puts the kept files back."))}
    missing = [name for name in _named(argv) if not _kept(before, cwd, name)]
    if missing:
        checkpoint["not_kept"] = missing[:MAX_NAMED_SKIPS]
    return {**result, "checkpoint": checkpoint}


def _kept(tree: RemoteTree, cwd: str, name: str) -> bool:
    """Whether everything at *name*, as the command spells it, has a copy; nothing there needs none."""
    path = _place(cwd, name)
    if path == cwd:
        return True
    if not path.startswith(cwd.rstrip("/") + "/"):
        return False
    rel = path[len(cwd.rstrip("/")) + 1:]
    return tree.covers(rel) and not any(item.startswith(rel + "/") for item in tree.excluded)


__all__ = ["RemoteCheckpointHistory", "RemoteRefusal", "allowed_now", "capture", "remote_root", "replaces_files", "root_state",
           "run_kept", "split_root"]
