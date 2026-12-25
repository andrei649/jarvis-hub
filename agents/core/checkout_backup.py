"""The encrypted copy behind ``scripts/backup-data.sh`` and ``scripts/backup-data.ps1`` (H253).

``nerva backup create`` archives the data root. These scripts copy the two data folders of a
checkout, ``agents/data`` and ``memory_logs``, which hold the stored credentials and, when no
JARVIS_SECRET_KEY is set, the key that opens them. So the copy is made and sealed by the same
code as the hub's own backups (``agents.core.backup``), with the same key: consistent database
snapshots, never a plain file on disk, and nothing written when there is no key to seal it.

The archive holds the folders under their paths in the checkout, so it is not a backup of a
data root: its own name keeps it out of the hub's listing, and :func:`restore` refuses one of
the hub's. Not archived, as in the hub's own backups: earlier backups, the generated backup
key file, process marks and the rebuildable chat index.

    python -m agents.core.checkout_backup create <checkout> <destination>
    python -m agents.core.checkout_backup restore <checkout> <archive>
"""

from __future__ import annotations

import argparse
import secrets
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

from agents.core import archive_safe, backup
from agents.core.paths import data_root
from agents.core.secrets import SecretStoreError

FOLDERS = ("agents/data", "memory_logs")
PREFIX = "jarvis-data-"


def _crosses_a_link(checkout: Path, name: str) -> bool:
    path = checkout
    for part in name.split("/"):
        path = path / part
        if path.is_symlink() or path.is_junction():
            return True
    return False


def create(checkout: Path, dest: Path) -> dict | None:
    """Seal the data folders of *checkout* into one archive in *dest*; None when it has none.

    Raises :class:`backup.BackupKeyUnwritable`, with nothing written, when there is no key."""
    checkout, dest = Path(checkout), Path(dest)
    present = [name for name in FOLDERS if (checkout / name).is_dir()]
    if not present:
        return None
    cipher = backup._writing_cipher(None)
    dest.mkdir(parents=True, exist_ok=True)
    backup._sweep_abandoned_temps(dest, prefix=PREFIX)
    files: list[Path] = []
    skipped = 0
    for name in present:
        folder = checkout / name
        found, links = backup._archivable_files(folder)
        skipped += links
        # an earlier copy may be in here too, when the destination is one of the folders
        files += [path for path in found if not path.name.startswith((PREFIX, "." + PREFIX))
                  and not backup._is_within(path, backup.default_backup_dir(folder))]
    stamp = datetime.now(UTC)
    manifest = {"created_at": stamp.isoformat(), "source_root": str(checkout),
                "version": backup.BACKUP_VERSION, "folders": present, "encrypted": True,
                "dbs": [], "file_count": 0, "dropped": [], "skipped_links": skipped}
    archive = dest / f"{PREFIX}{stamp:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}.tar.gz.enc"
    backup._write_archive(archive, checkout, files, manifest, cipher)
    return {"archive": str(archive), "bytes": archive.stat().st_size, **manifest,
            "key_note": backup.backup_key_note(),
            "linked": [name for name in present if _crosses_a_link(checkout, name)]}


def restore(checkout: Path, archive: Path) -> dict:
    """Drill *archive*, then write its folders over those in *checkout*.

    Files the archive does not hold are left as they are. Raises ``ValueError`` when the
    archive is not one of :func:`create`'s or fails the drill, before anything is written."""
    checkout, archive = Path(checkout), Path(archive)
    report = backup.verify_backup(str(archive))
    folders = (report["manifest"] or {}).get("folders")
    if not isinstance(folders, list) or not folders or not set(folders) <= set(FOLDERS):
        raise ValueError("it is not a copy made by backup-data; a backup the hub made is restored with "
                         "`nerva backup restore`")
    if not report["ok"]:
        raise ValueError(report["problem"] or "a database in it is damaged")
    with backup._readable_archive(archive, None) as plain:
        written = archive_safe.extract_tar_path(plain, checkout, limits=backup.backup_limits(),
                                                compression="gz", exclude_top=(backup._MANIFEST_NAME,))
    for parts in written:
        # a journal left by the database this one replaces would be replayed over it
        path = checkout.joinpath(*parts)
        if backup.is_state_db(path):
            for suffix in backup._SQLITE_SIDECARS:
                path.with_name(path.name + suffix).unlink(missing_ok=True)
    for name in folders:
        if (checkout / name).is_dir():
            backup._discard_session_index(checkout / name)      # it indexes the chats just replaced
    return {"folders": folders, "file_count": len(written)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agents.core.checkout_backup",
                                     description="The encrypted copy the backup-data scripts make and restore.")
    verbs = parser.add_subparsers(dest="verb", required=True)
    for verb, what in (("create", "destination"), ("restore", "archive")):
        command = verbs.add_parser(verb)
        command.add_argument("checkout", type=Path)
        command.add_argument(what, type=Path)
    args = parser.parse_args(argv)
    for problem in backup.load_hub_keys():
        print(problem, file=sys.stderr)
    failed = "no backup was made" if args.verb == "create" else "nothing was restored"
    try:
        if args.verb == "restore":
            done = restore(args.checkout, args.archive)
            print(f"Restored {done['file_count']} file(s) into {', '.join(done['folders'])}")
            return 0
        made = create(args.checkout, args.destination)
    except backup.BackupKeyUnwritable as exc:
        print(exc.strerror, file=sys.stderr)
        return 1
    except SecretStoreError as exc:
        print(f"{backup.undecryptable_note(args.archive.name, exc)}; {failed}", file=sys.stderr)
        return 1
    except archive_safe.ArchiveRejected as exc:
        done = "the folders hold a partial restore" if exc.partial else failed
        print(f"archive rejected: {exc}; {done}", file=sys.stderr)
        return 1
    except (ValueError, sqlite3.Error) as exc:
        print(f"{exc}; {failed}", file=sys.stderr)
        return 1
    except OSError as exc:          # a restore can stop here after its first write
        print(f"{exc}; {failed if args.verb == 'create' else 'the restore did not finish'}", file=sys.stderr)
        return 1
    if made is None:
        print(f"Nothing to back up yet (no {' or '.join(FOLDERS)}).")
    else:
        print(f"Backup created: {made['archive']} ({made['file_count']} files, {made['bytes']:,d} B)")
        print(made["key_note"])
        for name in made["linked"]:
            print(f"{name} is a link here. Its files are in the backup, but a restore never writes through a link: "
                  "before you restore, put a real folder in its place, or restore into another checkout and copy them.")
    root = data_root()
    if not any(backup._is_within(root, args.checkout / name) for name in FOLDERS):
        print(f"This does not hold the data folder in use, {root}: back that up with `nerva backup create`.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
