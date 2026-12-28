"""confine_macos.py — the sandbox of a language server on macOS: ``sandbox-exec``.

The same allowlist as ``bwrap`` gives on Linux, written as a Seatbelt profile that denies by default:
the system's own directories, the server's runtime and the workspace can be read, the server's state
directory can be written, no address can be reached, and nothing of the workspace can be started. The
owner's home and Nerva's data root stay unreadable apart from what is named. Of the folders above an
allowed path only the attributes are readable: node looks at each of them to resolve a path.

Apple calls ``sandbox-exec`` deprecated and still ships it with every macOS; its own services and
several browsers are held by the same system. :func:`available` therefore tries it: a profile that
does not start a program, or does not stop one, counts as no sandbox, and then no server starts.
"""

from __future__ import annotations

import functools
import logging
import os
import subprocess  # nosec B404 — one Apple binary by its absolute path, never a shell
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path, PurePath, PurePosixPath

logger = logging.getLogger("jarvis.codeintel.lsp")

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
#: Readable by every sandboxed program. The Homebrew prefix holds the libraries of its programs.
#: ``/System`` itself is not named: ``/System/Volumes/Data`` is another way to the owner's files.
SYSTEM_DIRS = ("/usr", "/bin", "/sbin", "/System/Library", "/System/Cryptexes", "/System/Volumes/Preboot",
               "/System/iOSSupport", "/Library/Apple", "/Library/Frameworks",
               "/Library/Developer/CommandLineTools", "/opt/homebrew", "/private/var/db/dyld",
               "/private/var/db/timezone", "/private/etc/ssl", "/private/etc/localtime")
LINKS = ("/etc", "/tmp", "/var")  # nosec B108 — links that macOS has at its root, looked at and not used
#: Where the owner's files are. ``system.sb`` is Apple's and can allow reading more than a server needs
#: (on a macOS 15 runner it let a program read a file in the temporary folder), so these are closed again
#: after it; a folder that is named for the server is opened after that.
OWNERS = ("/Users", "/Volumes", "/System/Volumes/Data", "/private/var/folders", "/private/tmp", "/private/var/root")
#: For an install: how names are looked up and certificates are checked.
NETWORK_FILES = ("/private/etc/resolv.conf", "/private/etc/hosts", "/private/var/run", "/Library/Keychains",
                 "/Library/Preferences/com.apple.networkd.plist", "/Library/Preferences/SystemConfiguration")
NETWORK_SERVICES = ("com.apple.SecurityServer", "com.apple.trustd", "com.apple.trustd.agent", "com.apple.dnssd.service",
                    "com.apple.networkd", "com.apple.SystemConfiguration.configd", "com.apple.SystemConfiguration.DNSConfiguration",
                    "com.apple.ocspd")
#: What the last trial of :func:`available` saw when the sandbox did not hold; empty otherwise.
why: list[str] = []


def _quoted(path: str) -> str:
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _paths(kind: str, paths: Iterable[str]) -> str:
    return " ".join(f"({kind} {_quoted(path)})" for path in paths)


def profile(*, read: Iterable[PurePath], write: Iterable[PurePath], run: Iterable[PurePath], network: bool = False) -> str:
    """The Seatbelt profile: *read* and *write* are folders, *run* those whose programs may start."""
    readable = [*SYSTEM_DIRS, *dict.fromkeys(str(path) for path in read)]
    writable = list(dict.fromkeys(str(path) for path in write))
    above = {str(parent) for path in (*readable, *writable) for parent in PurePosixPath(path).parents}
    lines = [
        "(version 1)",
        "(deny default)",
        '(import "system.sb")',
        f"(deny file-read* file-write* {_paths('subpath', OWNERS)})",       # the later rule wins
        "(allow process-fork)",
        "(allow process-info* (target same-sandbox))",
        "(allow signal (target same-sandbox))",
        "(allow sysctl-read)",
        "(allow ipc-posix-sem)",
        f"(allow process-exec* {_paths('subpath', [*SYSTEM_DIRS, *dict.fromkeys(str(path) for path in run)])})",
        f"(allow file-read* {_paths('subpath', readable)} (literal \"/\"))",
        f"(allow file-read-metadata {_paths('literal', sorted(above))} {_paths('literal', LINKS)})",
        '(allow file-read* file-write-data (literal "/dev/null") (literal "/dev/zero") (literal "/dev/dtracehelper"))',
        '(allow file-read* (literal "/dev/random") (literal "/dev/urandom"))',
        '(allow file-ioctl (literal "/dev/dtracehelper"))',
        f"(allow file-read* file-write* {_paths('subpath', writable)})",
    ]
    if network:
        lines += ["(allow network-outbound)", "(allow system-socket)",
                  f"(allow file-read* {_paths('subpath', NETWORK_FILES)})",
                  "(allow mach-lookup " + " ".join(f'(global-name "{name}")' for name in NETWORK_SERVICES) + ")"]
    else:
        lines.append("(deny network*)")               # after the import, whatever that one allows
    return "\n".join(lines) + "\n"


def command(argv: list[str], *, read: Iterable[Path], write: Iterable[Path], run: Iterable[Path],
            network: bool = False) -> list[str]:
    return [SANDBOX_EXEC, "-p", profile(read=read, write=write, run=run, network=network), *argv]


@functools.lru_cache(maxsize=1)
def available() -> bool:
    """``sandbox-exec`` starts a program here, and one that it starts cannot read what is not named."""
    if sys.platform != "darwin" or not os.path.isfile(SANDBOX_EXEC):
        return False
    with tempfile.TemporaryDirectory() as folder:
        secret = Path(folder).resolve() / "secret"
        secret.write_text("x", encoding="utf-8")

        said: list[str] = []

        def code(*argv: str) -> int:
            done = subprocess.run(  # nosec B603 — absolute binaries, fixed arguments
                command(list(argv), read=(), write=(), run=()), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, cwd="/", timeout=20, check=False)
            said.append(f"{argv[0]} ended with {done.returncode}: {done.stderr.decode(errors='replace').strip()[-200:]}")
            return done.returncode

        try:
            works = code("/bin/cat", "/usr/bin/true") == 0 and code("/bin/cat", str(secret)) != 0
        except (OSError, subprocess.SubprocessError) as exc:
            works = False
            said.append(type(exc).__name__)
    why[:] = [] if works else said
    if not works:
        logger.warning("sandbox-exec does not hold a program on this Mac; no language server will start (%s)",
                       "; ".join(said))
    return works


__all__ = ["available", "command", "profile"]
