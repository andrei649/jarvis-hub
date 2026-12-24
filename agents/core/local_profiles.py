"""Discover running profiles on this installation for an explicit local owner request."""
from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from agents.core import install_identity
from agents.core import profile_endpoint as endpoint
from agents.core.paths import (
    PROFILE_ENV,
    data_root,
    install_root,
    profile_error,
    profile_name,
    profile_retired,
    profiles_root,
    renamed_to,
    retired_marker,
)

#: ``backup.pre_forget_dir`` keeps a profile's pre-forget copies beside it under this name.
FORGET_ARCHIVES = "-forget-archives"
#: What an interrupted removal (``.trash.<name>.<id>``) or import (``.import.<name>.<id>``)
#: leaves behind. No profile name can hold a dot, so neither is ever taken for a profile.
_LEFTOVER = re.compile(r"\.(?:trash|import)\.([a-z0-9][a-z0-9_-]{0,31})\.[0-9a-f]+\Z")
#: Where a profile keeps its one-line note, and how long that may be.
DESCRIPTION_FILE, DESCRIPTION_MAX = "profile.json", 200
#: Held by the one command that is creating, moving, archiving or deleting profiles.
_LOCK, _LOCK_WAIT = ".manage.lock", 10.0
#: What a process of another profile inherits. Its keys and settings come from its own .env.
SYSTEM_ENV = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE",
    "COMSPEC", "PATHEXT", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES",
    "PROGRAMFILES(X86)", "PROGRAMW6432", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
    "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "DISPLAY", "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
})


class ProfileError(ValueError):
    pass


def _linked(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def description(root: Path) -> str:
    """The profile's one-line note. The file may come from an imported archive, so what
    does not print is dropped and the length is bounded."""
    path = root / DESCRIPTION_FILE
    if path.is_symlink() or not path.is_file():
        return ""
    try:
        with path.open("rb") as source:
            value = json.loads(source.read(64 * 1024))
    except (OSError, ValueError):
        return ""
    text = value.get("description") if isinstance(value, dict) else None
    if not isinstance(text, str):
        return ""
    return "".join(ch for ch in text if ch.isprintable()).strip()[:DESCRIPTION_MAX]


def _base(environ: Mapping[str, str]) -> Path:
    root = profiles_root(install_root(environ))
    if _linked(root) or (root.exists() and not root.is_dir()):
        raise ProfileError("profile directory is linked or is not a directory")
    return root


def _name(name: str) -> str:
    if name != name.strip() or name == "default" or not name:
        raise ProfileError("use a non-default profile name without surrounding spaces")
    refused = profile_error({PROFILE_ENV: name})
    if refused:
        raise ProfileError(refused)
    if name.endswith(FORGET_ARCHIVES):
        raise ProfileError(f"names ending in {FORGET_ARCHIVES} are reserved for the copies a forget keeps")
    return name


@contextmanager
def managing(base: Path) -> Iterator[None]:
    """One command at a time creates, moves, archives or deletes profiles here.

    Two at once would each act on what it saw before the other: a delete that lost to a
    rename would report the renamed profile as deleted. The lock is the kernel's, so a
    killed command leaves nothing to clean.
    """
    if not base.is_dir():
        yield                           # there is no profile to act on
        return
    path = base / _LOCK
    if path.is_symlink():
        raise ProfileError(f"{path} is a link")
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT, 0o600), "r+b") as handle:
        deadline = time.monotonic() + _LOCK_WAIT
        while True:
            try:
                install_identity._file_lock(handle, blocking=False)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ProfileError("another profile command is still running. "
                                       "Run this again when it has finished") from None
                time.sleep(0.1)
        try:
            yield
        finally:
            install_identity._file_unlock(handle)


def _being_managed(base: Path) -> bool:
    """Whether a command is changing profiles right now (a look: it waits for nothing)."""
    try:
        with (base / _LOCK).open("rb") as handle:
            install_identity._file_lock(handle, blocking=False)
            install_identity._file_unlock(handle)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def forget_archives(root: Path) -> Path | None:
    """The folder of the profile's own pre-forget copies, when there is one. A folder the
    owner chose for every profile (JARVIS_FORGET_ARCHIVE_DIR) is never taken for it."""
    folder = root.with_name(root.name + FORGET_ARCHIVES)
    chosen = os.environ.get("JARVIS_FORGET_ARCHIVE_DIR")
    if chosen and os.path.realpath(chosen) == os.path.realpath(folder):
        return None
    return folder if os.path.lexists(folder) else None


def leftovers(base: Path, name: str | None = None) -> dict[str, list[Path]]:
    """Folders a removal or import that stopped halfway left, by profile name. Only true
    while nothing else manages profiles (:func:`managing`): a running one has such a folder too."""
    found: dict[str, list[Path]] = {}
    if not base.is_dir():
        return found
    for path in sorted(base.iterdir()):
        match = _LEFTOVER.match(path.name)
        if match is not None and name in (None, match[1]):
            found.setdefault(match[1], []).append(path)
    return found


def moved_with_copies_left(root: Path) -> str | None:
    """The profile that was renamed from *root*'s name while its forget copies stayed there."""
    now = renamed_to(root)
    if now is None or root.exists() or forget_archives(root) is None:
        return None
    target = root.with_name(now)
    return now if target.is_dir() and forget_archives(target) is None else None


def _stray_copies(root: Path) -> str | None:
    """Why a profile that does not exist still has forget copies, and what to do about them."""
    copies = forget_archives(root)
    if copies is None or root.exists():
        return None
    now = moved_with_copies_left(root)
    if now:
        return (f"the forget copies in {copies} belong to {now}, which was named {root.name}. "
                f"Run `nerva profile rename {root.name} {now}` again to move them")
    return (f"forget copies of an earlier profile named {root.name} are still in {copies}. Move that folder "
            f"away to keep them, or run `nerva profile delete {root.name}` to delete them")


def _unfinished(base: Path, name: str | None = None, *, alone: bool) -> dict[str, str]:
    """Each name whose removal, rename or import stopped halfway, with what finishes it.
    *alone* says that no other command is in the middle of one."""
    found: dict[str, str] = {}
    entries = list(base.iterdir()) if name is None and base.is_dir() else []
    if alone:
        for path in entries:
            owner = path.name.removesuffix(FORGET_ARCHIVES)
            if owner != path.name and owner != "default" and profile_error({PROFILE_ENV: owner}) is None:
                found[owner] = _stray_copies(base / owner) or ""
        if name:
            found[name] = _stray_copies(base / name) or ""
        for key in leftovers(base, name):
            found[key] = f"a removal or import of {key!r} did not finish. Run `nerva profile delete {key}` first"
    for root in [base / name] if name else entries:
        why = profile_retired(root) if root.is_dir() and not _linked(root) else None
        if why:
            found[root.name] = why
    return {key: why for key, why in found.items() if why}


def require_free(base: Path, name: str) -> Path:
    """The path for a new profile *name*, refused while anything still uses the name.
    The caller holds :func:`managing`."""
    root = base / name
    if _linked(root):
        raise ProfileError("profile path is linked")
    unfinished = _unfinished(base, name, alone=True).get(name)
    if unfinished:
        raise ProfileError(unfinished)
    if root.exists():
        raise ProfileError(f"a profile named {name} already exists")
    return root


def _selected(environ: Mapping[str, str]) -> str:
    raw = str(environ.get(PROFILE_ENV, "") or "")
    if raw != raw.strip():
        raise ProfileError("selected profile name must not have surrounding spaces")
    refused = profile_error(environ)
    if refused:
        raise ProfileError(refused)
    return profile_name(environ) or "default"


def status(environ: Mapping[str, str]) -> dict:
    active = _selected(environ)
    root = data_root(environ)
    if active != "default":
        _base(environ)
        if _linked(root):
            raise ProfileError("selected profile path is linked")
    return {"active": active, "data_root": str(root),
            "exists": root.is_dir()}


def list_profiles(environ: Mapping[str, str]) -> dict:
    active = _selected(environ)
    base = _base(environ)
    names = ["default"]
    busy = _being_managed(base)       # then what looks half done is only not done yet
    unfinished = _unfinished(base, alone=not busy)
    if base.exists():
        for path in base.iterdir():
            if (path.name == path.name.strip() and path.name != "default"
                    and profile_error({PROFILE_ENV: path.name}) is None):
                if _linked(path):
                    raise ProfileError(f"profile path is linked: {path.name}")
                if path.is_dir() and path.name not in unfinished and not path.name.endswith(FORGET_ARCHIVES):
                    names.append(path.name)
    return {"active": active, "unfinished": {} if busy else dict(sorted(unfinished.items())), "profiles": [
        {"name": name, "data_root": str(data_root({**environ, PROFILE_ENV: name})),
         "active": name == active} for name in sorted(names)
    ]}


def create(environ: Mapping[str, str], name: str) -> dict:
    _selected(environ)
    _name(name)
    base = _base(environ)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    if _linked(base):
        raise ProfileError("profile path is linked")
    with managing(base):
        root = require_free(base, name)
        root.mkdir(mode=0o700, exist_ok=False)
        retired_marker(root).unlink(missing_ok=True)   # asked for by name: the name is open again
    return {"name": name, "data_root": str(root), "created": True}


def _origin(env: Mapping[str, str], root: Path, installation: str, deadline: float) -> str | None:
    try:
        port, marker = endpoint.read(env)
        host = endpoint.browser_host(root, installation)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        # No proxy, redirects, credentials or URLs supplied by a sibling profile.
        connection = HTTPConnection("127.0.0.1", port, timeout=min(remaining, 0.6))
        try:
            connection.request("GET", "/healthz", headers={
                "Host": f"{host}:{port}", endpoint.HEADER: "probe",
            })
            response = connection.getresponse()
            expected = "default" if env[PROFILE_ENV] == "default" else marker
            if response.status == 200 and response.getheader(endpoint.HEADER) == expected:
                return f"http://{host}:{port}"
        finally:
            connection.close()
    except (OSError, RuntimeError, ValueError, HTTPException):
        return None
    return None


def discover(environ: Mapping[str, str], installation: str) -> dict:
    inventory = list_profiles(environ)
    rows = sorted(inventory["profiles"], key=lambda row: (not row["active"], row["name"] != "default"))
    deadline = time.monotonic() + 3
    profiles = []
    for row in rows[:32]:
        if time.monotonic() >= deadline:
            break
        name = row["name"]
        origin = _origin({**environ, PROFILE_ENV: name}, Path(row["data_root"]), installation, deadline)
        profiles.append({"name": name, "origin": origin})
    return {"active": inventory["active"], "profiles": profiles, "truncated": len(profiles) < len(rows)}
