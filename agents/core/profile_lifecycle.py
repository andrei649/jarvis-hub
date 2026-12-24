"""Describe, rename, remove, export and import named profiles (H036, H250).

Every operation here is offline and owner-run (``nerva profile ...``). The rules:

- A removal or rename needs the profile to itself: the hub's kernel lock, no headless
  runtime mark, and (where the system can tell) no other process with its files open.
- One such command runs at a time (``local_profiles.managing``) and decides on what it
  finds then, so two at once cannot both report the same profile as theirs.
- The name is closed before anything moves. ``paths.retired_marker`` is written while the
  lock is held, so a hub that starts in between finds its name closed and stops. The lock
  has to be released before the move, because Windows cannot rename a directory that
  holds an open file.
- A profile first moves aside in one rename and only then is deleted. A rename that fails
  leaves it whole; one that is interrupted is finished by the same command.
- One audit row precedes and one follows each change, in the default profile's log: the
  profile's own log goes with it.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import time
from collections.abc import Callable, Mapping
from contextlib import closing, suppress
from pathlib import Path

from agents.core import backup, estop, install_identity
from agents.core.local_profiles import (
    DESCRIPTION_FILE,
    DESCRIPTION_MAX,
    FORGET_ARCHIVES,
    ProfileError,
    _base,
    _linked,
    _name,
    _selected,
    _stray_copies,
    description,
    forget_archives,
    leftovers,
    list_profiles,
    managing,
    moved_with_copies_left,
    require_free,
)
from agents.core.paths import install_root, profile_retired, retired_marker
from agents.core.persistence.json_store import atomic_write_json
from agents.core.security import key_places

_SCAN_MAX_BYTES = 32 * 1024 ** 2   # a store larger than this is not searched for old paths


class ProfileFailed(RuntimeError):
    """The request was valid, but the profile's state or the system did not allow it."""


# ── what a profile looks like ────────────────────────────────────────────────

def _existing(environ: Mapping[str, str], name: str) -> Path:
    root = _base(environ) / _name(name)
    if _linked(root):
        raise ProfileError("profile path is linked")
    if not root.is_dir():
        raise ProfileError(profile_retired(root) or f"there is no profile named {name}")
    return root


def _not_selected(environ: Mapping[str, str], name: str) -> None:
    if _selected(environ) == name:
        raise ProfileError(f"{name} is the profile selected for this command. "
                           "Run it without -p, JARVIS_PROFILE and NERVA_PROFILE")


def describe(environ: Mapping[str, str], name: str, text: str | None = None) -> dict:
    root = _existing(environ, name)
    if text is not None:
        text = text.strip()
        if len(text) > DESCRIPTION_MAX or not text.isprintable():
            raise ProfileError(f"a description is one line of at most {DESCRIPTION_MAX} plain characters")
        with managing(root.parent):
            _existing(environ, name)
            if profile_retired(root):
                raise ProfileFailed(profile_retired(root))
            atomic_write_json(root / DESCRIPTION_FILE, {"description": text})
    return {"name": name, "data_root": str(root), "description": description(root)}


def overview(environ: Mapping[str, str]) -> dict:
    """The inventory with each profile's note and whether a hub or runtime has it open."""
    result = list_profiles(environ)
    for row in result["profiles"]:
        root = Path(row["data_root"])
        row["running"] = install_identity.hub_lock_taken(root) or _runtime_of(root) is not None
        row["description"] = "" if row["name"] == "default" else description(root)
    return result


# ── in use ───────────────────────────────────────────────────────────────────

def _pids_with_open_files(root: Path) -> list[int]:
    """Processes with a file under *root* open (Linux). Elsewhere nothing can be told:
    Windows then refuses the move itself, and other systems only see the two marks."""
    proc = Path("/proc")
    if not (proc / "self" / "fd").is_dir():
        return []
    prefix = os.path.realpath(root) + os.sep
    held = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        links = []
        try:
            for fd in (entry / "fd").iterdir():
                with suppress(OSError):      # closed while the list was read
                    links.append(os.readlink(fd))
        except OSError:            # another account's process, or one that just ended
            continue
        own = entry.name == str(os.getpid())
        if any(link.startswith(prefix)
               and not (own and link == prefix + install_identity.HUB_LOCK_FILE) for link in links):
            held.append(int(entry.name))
    return sorted(held)


def _runtime_of(root: Path) -> int | None:
    """The pid of the headless runtime (``scripts/coordinator.py``) that has *root* open.

    The runtime takes no kernel lock; its mark is a pid, which stays after a crash or a power
    cut and may then name any program. It is discounted only when that program is plainly
    another one: started after the mark was written, and not a coordinator by its command line."""
    mark = root / backup._RUNTIME_PID
    if not backup.runtime_running_elsewhere(root):
        return None
    pid = backup._pid_in(mark)
    try:
        import psutil

        other = psutil.Process(pid)
        words = (" ".join(other.cmdline()) or other.name()).lower()     # a kernel thread has no command line
        if words and "coordinator" not in words and other.create_time() > mark.stat().st_mtime + 2:
            return None
    except Exception:  # noqa: BLE001 (psutil missing, or it may not look: the mark stands)
        return pid
    return pid


def _hub_of(root: Path) -> str | None:
    if not install_identity.hub_lock_taken(root):
        return None
    pid = backup._pid_in(root / install_identity.HUB_LOCK_FILE)
    return f"its hub is running (pid {pid or 'unknown'}). Stop it"


def _other_user_of(root: Path) -> str | None:
    """What uses the profile besides a hub, and what to do about it."""
    runtime = _runtime_of(root)
    if runtime:
        return (f"its headless runtime is running (pid {runtime}). Stop it, or delete "
                f"{root / backup._RUNTIME_PID} if that process is another program")
    pids = _pids_with_open_files(root)
    if pids:
        return "another program has its files open (" + ", ".join(f"pid {pid}" for pid in pids[:5]) + "). Close it"
    return None


def _retire(root: Path, record: dict) -> None:
    """Close the profile's name while nothing uses the profile, or raise ProfileFailed."""
    marker = retired_marker(root)
    try:
        with install_identity.exclusive_root(root):
            busy = _other_user_of(root)
            if busy is None:
                atomic_write_json(marker, {**record, "at": int(time.time())})
                # A runtime marks its root without the lock: look again now the name is closed.
                busy = _other_user_of(root)
                if busy:
                    marker.unlink(missing_ok=True)
    except install_identity.HubAlreadyRunning as exc:
        busy = f"its hub is running (pid {exc.pid or 'unknown'}). Stop it"
    if busy:
        raise ProfileFailed(f"{root.name} is in use: {busy} and run this again")


# ── audit ────────────────────────────────────────────────────────────────────

def _record(environ: Mapping[str, str], action: str, text: str) -> None:
    record_in(install_root(environ), action, text, of="the default profile")


def record_in(root: Path, action: str, text: str, *, of: str = "the new profile") -> None:
    """One row in the audit log of the profile at *root*."""
    from agents.core.security.audit import AuditKeyMissing, open_offline
    from agents.core.security.types import SecurityEvent, SecurityEventType

    try:
        log = open_offline(str(root / "security" / "audit.db"))
        with closing(log):
            log.log(SecurityEvent(event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(),
                                  content_preview=text, action_taken=action))
    except AuditKeyMissing as exc:
        raise ProfileFailed(f"{exc}. Nothing was changed") from exc
    except (OSError, sqlite3.Error) as exc:
        raise ProfileFailed(f"the audit log of {of} cannot be written "
                            f"({type(exc).__name__})") from exc


# ── delete ───────────────────────────────────────────────────────────────────

def _measure(trees: list[Path]) -> tuple[int, int]:
    count = size = 0
    for tree in trees:
        if _linked(tree):
            continue                    # only the link itself goes
        for folder, _dirs, files in os.walk(tree):
            for file in files:
                count += 1
                try:
                    size += os.lstat(os.path.join(folder, file)).st_size
                except OSError:
                    continue
    return count, size


def plan_delete(environ: Mapping[str, str], name: str) -> dict:
    """What a deletion would remove. Reads only."""
    base, root = _base(environ), _base(environ) / _name(name)
    if _linked(root):
        raise ProfileError("profile path is linked")
    _not_selected(environ, name)
    rest = leftovers(base, name).get(name, [])
    archives = forget_archives(root)
    if not root.is_dir():
        if moved_with_copies_left(root):
            raise ProfileError(_stray_copies(root))      # they are that profile's
        if not rest and not archives:
            raise ProfileError(profile_retired(root) or f"there is no profile named {name}")
    trees = [tree for tree in (root if root.is_dir() else None, archives, *rest) if tree is not None]
    files, size = _measure(trees)
    busy = (_hub_of(root) or _other_user_of(root)) if root.is_dir() else None
    return {"name": name, "data_root": str(root), "deleted": False, "files": files, "bytes": size,
            "folders": [str(tree) for tree in trees],
            "backups": len(backup.list_backups(str(backup.default_backup_dir(root)))),
            "forget_archives": str(archives) if archives else None, "in_use": busy}


def _make_writable(tree: Path) -> None:
    os.chmod(tree, 0o700)  # nosec B103  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
    for folder, dirs, files in os.walk(tree):          # a folder is opened up before it is entered
        for entry in (os.path.join(folder, name) for name in dirs):
            if not _linked(Path(entry)):
                os.chmod(entry, 0o700)  # nosec B103  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        if os.name == "nt":              # a read-only file cannot be deleted there
            for name in files:
                entry = os.path.join(folder, name)
                if not _linked(Path(entry)):
                    os.chmod(entry, stat.S_IWRITE)


def _remove_tree(tree: Path) -> None:
    """Delete *tree*. A link inside it is unlinked; what it points at is never entered."""
    if _linked(tree) or not tree.is_dir():
        if tree.is_symlink() or not tree.is_dir():
            tree.unlink(missing_ok=True)
        else:
            os.rmdir(tree)                              # a Windows junction
        return
    try:
        shutil.rmtree(tree)
    except OSError:
        if not tree.exists():
            return
        _make_writable(tree)
        shutil.rmtree(tree)


def _keep_shared_state(environ: Mapping[str, str], root: Path) -> None:
    """The install id and the emergency stop belong to the whole installation, but older
    versions kept them in a profile. Move them to their shared place before the profile goes."""
    here = install_root(environ).absolute() == install_root().absolute()
    only_copy = (os.path.lexists(root / install_identity.ID_FILE)
                 and not os.path.lexists(install_root(environ) / install_identity.ID_FILE))
    if only_copy and (not here or install_identity.install_id() is None):
        raise ProfileFailed("this profile holds the installation's identity and it could not be moved")
    if os.path.lexists(root / estop.SENTINEL_NAME):
        if here:
            estop.is_engaged()
        if os.path.lexists(root / estop.SENTINEL_NAME):
            raise ProfileFailed("this profile holds the emergency stop and it could not be moved")


def delete(environ: Mapping[str, str], name: str) -> dict:
    """Remove a named profile for good. The caller has the owner's confirmation."""
    with managing(_base(environ)):
        return _delete(environ, name)


def _delete(environ: Mapping[str, str], name: str) -> dict:
    plan = plan_delete(environ, name)
    root = Path(plan["data_root"])
    size = f"{plan['files']} files, {plan['bytes']} bytes"
    if plan["in_use"]:
        raise ProfileFailed(f"{name} is in use: {plan['in_use']} and run this again")
    _record(environ, "profile_delete_started", f"profile {name}: deletion confirmed, {size}")
    forget_key = key_places.forgetting(root)        # H187
    if root.is_dir():
        _keep_shared_state(environ, root)
        _retire(root, {"state": "deleted"})
        try:
            os.rename(root, root.with_name(f".trash.{name}.{secrets.token_hex(4)}"))
        except OSError as exc:
            retired_marker(root).unlink(missing_ok=True)
            raise ProfileFailed(f"{name} could not be moved aside ({type(exc).__name__}), so nothing was "
                                "deleted. Close the programs that use it and run this again") from exc
    def remaining() -> list[Path]:
        copies = forget_archives(root)
        return [*leftovers(root.parent, name).get(name, []), *([copies] if copies else [])]

    for tree in remaining():
        try:
            _remove_tree(tree)
        except OSError:
            continue               # counted below
    left = [str(tree) for tree in remaining()]
    if root.exists():              # a program that had resolved the path earlier wrote there again
        left.append(str(root))
    if left:
        _record(environ, "profile_delete_incomplete", f"profile {name}: some files could not be deleted")
        raise ProfileFailed(f"{name} can no longer be used, but some of its files could not be deleted: "
                            f"{', '.join(left)}. Run `nerva profile delete {name}` again")
    forget_key()
    _record(environ, "profile_deleted", f"profile {name}: deleted, {size}")
    return {**plan, "deleted": True}


# ── rename ───────────────────────────────────────────────────────────────────

def _files_naming(root: Path, old: str) -> list[str]:
    """Stores under *root* that still hold the path *old*. They are reported and never
    rewritten: only the owner knows whether a stored path was meant to move."""
    needles = {old.encode("utf-8"), json.dumps(old)[1:-1].encode("utf-8")}
    found = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ("security", "backups", "logs", "cache")]
        for name in files:
            path = Path(folder, name)
            if name == backup._MANIFEST_NAME or _linked(path):
                continue
            try:
                found_as = path.stat()
                if stat.S_ISREG(found_as.st_mode) and found_as.st_size <= _SCAN_MAX_BYTES:   # a pipe never ends
                    data = path.read_bytes()
                    # A path that only starts with the old one (…/demo-2) is another folder.
                    if any(re.search(re.escape(needle) + rb"(?![a-z0-9_-])", data) for needle in needles):
                        found.append(path.relative_to(root).as_posix())
            except OSError:
                continue
    return sorted(found)


def rename(environ: Mapping[str, str], old: str, new: str) -> dict:
    with managing(_base(environ)):
        return _rename(environ, old, new)


def _move_copies(root: Path, target: Path) -> None:
    """The forget copies follow the profile that was just renamed from *root* to *target*."""
    copies = forget_archives(root)
    if copies is None:
        return
    try:
        os.rename(copies, target.with_name(target.name + FORGET_ARCHIVES))
    except OSError as exc:
        raise ProfileFailed(f"{root.name} is now {target.name}, but its forget copies are still in {copies} "
                            f"({type(exc).__name__}). Run this again to move them") from exc


def _rename(environ: Mapping[str, str], old: str, new: str) -> dict:
    base, root = _base(environ), _base(environ) / _name(old)
    target = base / _name(new)
    _not_selected(environ, old)
    if _linked(root):
        raise ProfileError("profile path is linked")
    if not root.is_dir():
        if moved_with_copies_left(root) != new:
            raise ProfileError(profile_retired(root) or f"there is no profile named {old}")
        _move_copies(root, target)      # what a rename that stopped there left to do
        return _renamed(old, new, root, target)
    require_free(base, new)
    _record(environ, "profile_rename_started", f"profile {old}: rename to {new}")
    _retire(root, {"state": "renamed", "to": new})
    try:
        retired_marker(target).unlink(missing_ok=True)
        os.rename(root, target)
    except OSError as exc:
        retired_marker(root).unlink(missing_ok=True)
        raise ProfileFailed(f"{old} could not be renamed ({type(exc).__name__}) and keeps its name. "
                            "Close the programs that use it and run this again") from exc
    _record(environ, "profile_renamed", f"profile {old}: renamed to {new}")
    _move_copies(root, target)
    return _renamed(old, new, root, target)


def _renamed(old: str, new: str, root: Path, target: Path) -> dict:
    return {"name": new, "renamed_from": old, "data_root": str(target),
            "old_paths_in": _files_naming(target, str(root))}


# ── export and import ────────────────────────────────────────────────────────

def _settings_of(root: Path) -> Callable[[str, str, object], object]:
    """Read-only settings of a profile this process does not run on."""
    def read(category: str, key: str, default: object = None) -> object:
        database = root / "settings.db"
        if not database.is_file():
            return default
        with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            row = conn.execute("SELECT value FROM settings WHERE category=? AND key=?", (category, key)).fetchone()
        return json.loads(row[0]) if row else default
    return read


def export(environ: Mapping[str, str], name: str, folder: Path) -> dict:
    """One encrypted archive of the whole profile, checked by unpacking it.

    There is no plain variant: the archive holds the profile's keys and its ``.env``.
    """
    root = _existing(environ, name)
    if profile_retired(root):
        raise ProfileFailed(profile_retired(root))
    out = folder.expanduser().resolve()
    if not out.is_dir():
        raise ProfileError(f"{folder} is not an existing folder")
    if backup._is_within(out, root):
        raise ProfileError("choose a folder outside the profile")
    with managing(root.parent):
        _existing(environ, name)
        return _export(environ, name, root, out)


def _export(environ: Mapping[str, str], name: str, root: Path, out: Path) -> dict:
    from agents.core.secrets import SecretStoreError

    try:
        made = backup.create_backup(source_root=str(root), out_dir=str(out), label=f"profile {name}",
                                    encrypt=True, setting=_settings_of(root))
    except sqlite3.Error as exc:
        raise ProfileFailed(f"a database of {name} could not be copied, so no archive was made ({exc})") from exc
    except SecretStoreError as exc:
        raise ProfileFailed(f"the backup key cannot be used, so no archive was made: {exc}") from exc
    archive = Path(made["archive"])
    try:
        report = backup.verify_backup(str(archive))
        if not report["ok"]:
            raise ProfileFailed(f"the archive did not pass its check: {report['problem'] or report['dbs']}")
        _record(environ, "profile_exported", f"profile {name}: exported to an encrypted archive, "
                                             f"{made['file_count']} files")
    except (ValueError, SecretStoreError) as exc:   # ArchiveRejected: past the limits an import has too
        archive.unlink(missing_ok=True)
        raise ProfileFailed(f"the archive could not be unpacked again: {exc}") from exc
    except BaseException:
        archive.unlink(missing_ok=True)
        raise
    return {"name": name, "archive": str(archive), "files": made["file_count"], "bytes": made["bytes"],
            "links_left_out": made["skipped_links"], "changed_while_reading": made["dropped"],
            "opens_with": backup._backup_key_source(None)[0].replace(
                f" (JARVIS_BACKUP_KEY is not set: {backup._SERVICE_ENV})", "")}


def import_archive(environ: Mapping[str, str], archive: Path, name: str, *,
                   adapt: Callable[[Path], None] | None = None, plain: bool = False) -> dict:
    """Unpack an encrypted archive as the new profile *name*, or leave nothing behind.

    Only an archive the owner's backup key opens is accepted. A profile carries hooks,
    plugins and keys, so an archive of unknown origin must not become one; *plain* says that
    the caller knows where this one comes from.

    *adapt* changes the unpacked profile before it gets its name (``paused_clone``) and writes
    the audit row itself, in the new profile: what is copied must not change, and that can be
    the default profile, whose log has the row otherwise.
    """
    _selected(environ)
    base = _base(environ)
    _name(name)
    archive = archive.expanduser()
    if not archive.is_file():
        raise ProfileError(f"there is no such archive: {archive}")
    if not plain and not backup._is_encrypted(archive.name):
        raise ProfileError("only an encrypted archive or a shared profile file can become a profile. Make one with "
                           "`nerva profile export` or `nerva backup create --encrypt`")
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    with managing(base):
        return _import(environ, archive, name, require_free(base, name), adapt)


def _import(environ: Mapping[str, str], archive: Path, name: str, root: Path,
            adapt: Callable[[Path], None] | None) -> dict:
    from agents.core.secrets import SecretStoreError

    staging = root.with_name(f".import.{name}.{secrets.token_hex(4)}")
    try:
        try:
            result = backup.unpack_new_root(str(archive), str(staging))
        except backup.BackupKeyMissing as exc:
            raise ProfileFailed(f"the backup key for this archive is not here: {exc.reason}") from exc
        except SecretStoreError as exc:
            raise ProfileFailed("the archive is damaged or was made with another backup key") from exc
        except ValueError as exc:
            raise ProfileFailed(f"the archive was refused: {exc}") from exc
        if not result["ok"]:
            raise ProfileFailed(f"the archive did not pass its check: {result['problem'] or result['dbs']}")
        manifest = json.loads((staging / backup._MANIFEST_NAME).read_text(encoding="utf-8"))
        if manifest.get("mode") == "quick":
            raise ProfileFailed("this is a quick backup: it holds the databases only, without the profile's keys, .env "
                                "and chats. Use `nerva profile export` or `nerva backup create --encrypt`")
        source = str(manifest.get("source_root") or "")
        # The id and the stop belong to the installation the archive came from.
        for foreign in (install_identity.ID_FILE, install_identity.LOCK_FILE, estop.SENTINEL_NAME):
            (staging / foreign).unlink(missing_ok=True)
        if adapt is not None:
            adapt(staging)
        old_paths = _files_naming(staging, source) if source else []
        if adapt is None:
            _record(environ, "profile_imported", f"profile {name}: imported, {result['file_count']} files")
        retired_marker(root).unlink(missing_ok=True)
        os.rename(staging, root)
    except BaseException:
        if staging.exists():
            _remove_tree(staging)
        raise
    return {"name": name, "data_root": str(root), "imported": True, "files": result["file_count"],
            "old_paths_in": old_paths}


__all__ = ["DESCRIPTION_FILE", "DESCRIPTION_MAX", "ProfileFailed", "delete", "describe", "description",
           "export", "import_archive", "overview", "plan_delete", "rename"]
