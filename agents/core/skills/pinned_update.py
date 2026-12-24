"""H024 — move an installed, commit-pinned skill to its source's current commit in place,
and the owner's named opt-out from such updates.

An update is an install of new bytes over a folder the same repository wrote: the route crosses
``skill.install`` and governed egress exactly as for an install
(``routers/skills._import_remote``), and the importer stages the whole new folder first.
What this module adds is the replacement:

* :func:`prepare` refuses, before anything is fetched, a folder that repository did not
  install, one that is at another commit than the owner looked at, one the owner opted out and
  (unless forced) one the owner edited or that came from another folder of the repository. The
  repository decides, not the label an install wrote: one repository has several (``openclaw``
  and ``skills`` for ``openclaw/skills``), and two repositories can share one. What the folder
  says about that is checked against the skill's lock (:mod:`.source_lock`), the hub's own copy
  of the record, held in the hash-chained audit;
* :meth:`UpdatePlan.publish` asks the same again when the new files are ready, copies the old
  folder outside every skills folder and swaps the two. The staged folder already carries
  ``PENDING_REVIEW`` and no signature, so the new bytes are never loadable unreviewed. When
  the swap fails the old folder is put back;
* :func:`recover_interrupted` puts it back at the next start when the process died between
  the two renames.

The commit comes from a tap, from the built-in import pin, or from the owner, who names it
(``POST /api/skills/imported/update``): that one works for every pinned import, also where no
tap can serve the skill's folder. :func:`recorded_source` says where the skill came from.

The opt-out (``<data>/skills/source-updates.json``) belongs to one *install* of a skill: it
holds the install id, so removing the skill and installing it again starts afresh. It stops
the vendored catalog's updates as well (``hermes_catalog``), and an unreadable file stops
every update rather than none. It does not hold a marketplace install, which is the owner's own
choice of a package.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import logging
import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import source_lock

logger = logging.getLogger("jarvis.skills.pinned_update")

#: Where the replaced folders are kept. Not under ``skills``: with a named profile that is the
#: owner's skills folder itself (``paths.user_skills_dir``).
BACKUP_PARTS = ("skill-update-backups",)
#: Holds the old folder, under its own name, between the two renames of a swap.
_HOLDING_PREFIX = ".update-"
CHOICES_PARTS = ("skills", "source-updates.json")
_FORMAT = "nerva-skill-source-updates/1"
#: A folder with more entries than this is reported as edited without reading the rest: an
#: install writes at most a SKILL.md and 64 references.
_MAX_ENTRIES = 2000
_MAX_NAMED_EDITS = 20
#: The hub's own records at the top of a skill folder; everything else is the skill.
_CONTROL = frozenset({"manifest.json", "SKILL.sig", "PENDING_REVIEW", "OWNER_APPROVED_IN_PROCESS",
                      "EXTERNAL_SOURCE"})
_LOCK = threading.RLock()


class UpdateRefused(Exception):
    """Why an update (or an opt-out) did not happen; ``message`` is written for the owner."""

    def __init__(self, reason: str, message: str, status: int = 409, files: tuple[str, ...] = ()):
        self.reason, self.message, self.status, self.files = reason, message, status, files
        super().__init__(reason)

    def as_dict(self) -> dict:
        out = {"ok": False, "error": self.message, "reason": self.reason}
        return {**out, "files": list(self.files)} if self.files else out


# ── the owner's choices ─────────────────────────────────────────────────────────

def _choices_path() -> Path:
    from agents.core.paths import data_path

    return Path(data_path(*CHOICES_PARTS))


def _read_choices() -> dict[str, dict]:
    try:
        data = json.loads(_choices_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        data = None
    rows = data.get("opted_out") if isinstance(data, dict) and data.get("format") == _FORMAT else None
    if not isinstance(rows, dict) or not all(
            isinstance(r, dict) and isinstance(r.get("install_id"), str) for r in rows.values()):
        raise UpdateRefused("choices_unavailable", "your list of skills opted out of updates could not be "
                                                   "read, so no skill is updated", 503)
    return rows


def _write_choices(rows: dict[str, dict]) -> None:
    from agents.core.persistence.json_store import atomic_write_json

    path = _choices_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, {"format": _FORMAT, "opted_out": rows})


def _install_id(target: Path) -> str:
    from .loader import install_id_of

    return install_id_of(target)


def _not_installed(slug: str) -> UpdateRefused:
    return UpdateRefused("not_installed", f"'{slug}' is not installed", 404)


def opted_out(target: Path) -> bool:
    """Whether the owner opted this install out of source updates (raises when unreadable)."""
    row = _read_choices().get(target.name)
    return row is not None and row["install_id"] == _install_id(target)


def refuse_opted_out(target: Path) -> None:
    if opted_out(target):
        raise UpdateRefused("opted_out", f"you opted '{target.name}' out of updates; opt it in first: "
                                         f"nerva skills opt-in {target.name}")


def list_opted_out(skills_dir: Path) -> list[str]:
    return sorted(slug for slug, row in _read_choices().items()
                  if (Path(skills_dir) / slug).is_dir() and row["install_id"] == _install_id(Path(skills_dir) / slug))


def choose(skills_dir: Path, slug: str, opt_out: bool) -> bool:
    """Record the owner's choice for one installed skill; whether it changed anything."""
    target = Path(skills_dir) / slug
    with _LOCK:
        rows = _read_choices()
        record = _record(target)
        if record is None:
            if not target.is_dir():
                raise _not_installed(slug)
            raise UpdateRefused("no_source", f"'{slug}' has no tap, import-pin or catalog source, so `nerva "
                                             "skills update` never touches it and there is nothing to opt out "
                                             "of; a marketplace install can still replace a skill you installed "
                                             "or published there")
        if opted_out(target) == opt_out:
            return False
        if opt_out:
            rows[slug] = {"install_id": _install_id(target), "at": time.time()}
        else:
            del rows[slug]
        _write_choices(rows)
    return True


# ── the update ──────────────────────────────────────────────────────────────────

def _record(target: Path) -> dict | None:
    """The install record of ``target`` when a pinned source wrote it, else None."""
    from .importer import _is_plain_dir, _is_plain_file

    sidecar = target / "manifest.json"
    if not _is_plain_dir(target) or not _is_plain_file(sidecar):
        return None
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not (isinstance(data, dict) and data.get("imported") is True and source_lock.revision_of(data)
            and isinstance(data.get("source_path"), str)):
        return None
    return data


def _same_source(recorded: str, asked: str) -> bool:
    """GitHub ignores case in ``owner/repo``; an address is the same only letter for letter."""
    return recorded.casefold() == asked.casefold() if "://" not in asked else recorded == asked


def _folder(record: dict) -> str:
    """The skill's folder in its repository, whatever its entry file is called."""
    return record["source_path"].rpartition("/")[0]


def _local_edits(target: Path, record: dict) -> tuple[str, ...]:
    """Every file that is not as the install wrote it: changed, deleted, added or a link."""
    prefix = _folder(record) + "/"
    # From a legacy manifest the hub built the SKILL.md itself; the source's digest is another file's.
    written = record.get("content_sha256" if record["source_path"].endswith("/SKILL.md") else "skill_md_sha256")
    if not written:
        raise UpdateRefused("edits_unknown", f"the hub kept no record of the SKILL.md it built for '{target.name}', "
                                             "so it cannot tell whether you edited it; --force replaces it and "
                                             "keeps a copy of the whole folder")
    recorded = {"SKILL.md": str(written)}
    for item in record.get("source_files") or []:
        path = item.get("path") if isinstance(item, dict) else None
        if isinstance(path, str) and path.startswith(prefix):
            recorded[path.removeprefix(prefix)] = str(item.get("content_sha256") or "")
    edits, seen, entries = set(), set(), 0

    def unreadable(exc: OSError) -> None:
        raise exc

    try:
        for folder, dirs, files in os.walk(target, onerror=unreadable, followlinks=False):
            here = Path(folder)
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            for name in [*files, *(d for d in dirs if (here / d).is_symlink())]:
                entries += 1
                path = here / name
                rel = path.relative_to(target).as_posix()
                if rel in _CONTROL and not path.is_symlink():
                    continue
                seen.add(rel)
                as_installed = (rel in recorded and not path.is_symlink() and path.is_file()
                                and hmac.compare_digest(hashlib.sha256(path.read_bytes()).hexdigest(),
                                                        recorded[rel]))
                if not as_installed:
                    edits.add(rel)
            if entries > _MAX_ENTRIES:
                break
    except OSError as exc:
        raise UpdateRefused("unreadable", f"the folder of '{target.name}' could not be read; nothing was "
                                          "changed", 503) from exc
    return tuple(sorted(edits | (set(recorded) - seen)))


@dataclass
class UpdatePlan:
    """One prepared replacement. ``backup`` is set once :meth:`publish` has swapped."""

    target: Path
    #: The repository, or the address a site or registry skill is served at (``site_sources``);
    #: ``commit`` is then the digest of what that address served, not a git commit.
    repo: str
    commit: str
    previous_commit: str
    #: The skill's folder in the repository at ``commit``; empty for the import pin, whose
    #: slugs are unique whatever the folder.
    folder: str = ""
    force: bool = False
    replaced: tuple[str, ...] = ()
    #: The folder the installed copy came from, when it is another one than ``folder``.
    moved_from: str = ""
    backup: Path | None = field(default=None)

    @property
    def current(self) -> bool:
        return self.commit == self.previous_commit

    def verify(self) -> None:
        """Raise unless this folder may be replaced now."""
        slug = self.target.name
        if not self.target.exists() and not self.target.is_symlink():
            raise _not_installed(slug)
        record = _record(self.target)
        if (record is None or record.get("source_catalog")
                or not _same_source(source_lock.source_of(record), self.repo)
                or _folder(record).rpartition("/")[2] != slug):
            raise UpdateRefused("not_from_source", f"'{slug}' was not installed from this source; it was left "
                                                   "as it is")
        refuse_opted_out(self.target)
        refused = source_lock.refusal(self.target, record, force=self.force or self.current)
        if refused is not None:
            raise UpdateRefused(*refused, 503 if refused[0] == "lock_unavailable" else 409)
        if source_lock.revision_of(record) != self.previous_commit:
            raise UpdateRefused("changed_since_check", f"'{slug}' is at another commit than the one you looked "
                                                       "at; run nerva skills check again")
        if self.current:
            return
        installed = _folder(record)
        moved = installed if self.folder and self.folder != installed else ""
        if moved and not self.force:
            raise UpdateRefused("other_folder", f"the source now has '{slug}' in {self.folder}, yours came from "
                                                f"{moved}: it may be another author's skill. --force installs it "
                                                "in place of yours and keeps a copy of the whole folder")
        self.moved_from = moved
        try:
            edits = _local_edits(self.target, record)
        except UpdateRefused as exc:
            if exc.reason != "edits_unknown" or not self.force:
                raise
            edits = ("SKILL.md",)
        if edits and not self.force:
            named = ", ".join(edits[:3]) + (f" and {len(edits) - 3} more" if len(edits) > 3 else "")
            raise UpdateRefused("local_edits", f"you changed files of this skill ({named}); --force replaces "
                                               "them and keeps a copy of the whole folder",
                                files=edits[:_MAX_NAMED_EDITS])
        self.replaced = edits

    def payload(self) -> dict:
        """What sets this apart from an install in the ``skill.install`` action."""
        return {"action": "update", "previous_commit": self.previous_commit}

    def review_note(self) -> str:
        return f"previous_commit={self.previous_commit}\ncommit={self.commit}\n"

    def publish(self, stage: Path, publish_no_replace) -> None:
        """Swap the prepared ``stage`` for the installed folder, keeping an exact copy. The swap
        is one entry of the skill ledger (H346); without that entry nothing moves."""
        from . import mutation_ledger

        try:
            with mutation_ledger.mutation(self.target, "update", actor="owner", origin=self.repo):
                self._publish(stage, publish_no_replace)
        except mutation_ledger.SkillLedgerError as exc:
            raise UpdateRefused("ledger_unavailable", f"the installed copy of '{self.target.name}' could not be kept "
                                                      f"in the skill ledger, so nothing was changed ({exc})", 503) from exc

    def _publish(self, stage: Path, publish_no_replace) -> None:
        self.verify()
        backup = self._copy_aside()
        # The old folder waits one level down in a folder without a SKILL.md of its own, on
        # the same volume: a discovery pass that meets it finds no skill there. Windows
        # cannot rename onto an existing folder, so the old one always moves first. It keeps
        # its name there, by which `recover_interrupted` puts it back.
        holding = None
        try:
            holding = Path(tempfile.mkdtemp(prefix=_HOLDING_PREFIX, dir=self.target.parent))
            os.rename(self.target, holding / self.target.name)
            try:
                publish_no_replace(stage, self.target)
            except OSError:
                os.rename(holding / self.target.name, self.target)
                raise
        except OSError as exc:
            logger.warning("could not swap skill folder %s", self.target.name, exc_info=True)
            if self.target.is_dir():
                shutil.rmtree(backup, ignore_errors=True)
                where = "it was left as it was"
            else:
                where = f"the hub puts the old folder back when it next starts; a copy is in {backup}"
            raise UpdateRefused("write_failed", f"the new files of '{self.target.name}' could not be put in "
                                                f"place; {where}", 503) from exc
        finally:
            if holding is not None and (self.target.is_dir() or not (holding / self.target.name).exists()):
                shutil.rmtree(holding, ignore_errors=True)
        self.backup = backup

    def _copy_aside(self) -> Path:
        from agents.core.paths import data_path

        backup = None
        try:
            parent = Path(data_path(*BACKUP_PARTS)) / self.target.name
            parent.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
            backup = Path(tempfile.mkdtemp(prefix=f"{stamp}-{self.previous_commit[:8]}-", dir=parent))
            shutil.copytree(self.target, backup, symlinks=True, dirs_exist_ok=True)
            return backup
        except (OSError, shutil.Error) as exc:
            logger.warning("could not back up skill folder %s", self.target.name, exc_info=True)
            if backup is not None:
                with contextlib.suppress(OSError):
                    shutil.rmtree(backup)
            raise UpdateRefused("backup_failed", f"the installed copy of '{self.target.name}' could not be "
                                                 "backed up, so nothing was changed", 503) from exc


def recover_interrupted(skills_dir: Path) -> list[str]:
    """Finish the swaps a killed process left half done; the skills put back.

    A skill with no folder gets its old one back. Where the new version is in place already,
    the old folder is a leftover (its copy was made before the swap) and goes. Anything in a
    holding folder that is not a pinned install is not ours and is left alone. A swap that is
    running in another process meets a refused rename and reports a failed update."""
    from . import mutation_ledger
    from .importer import _is_plain_dir, _publish_stage_no_replace

    root, restored = Path(skills_dir), []
    try:
        left = [(holding, old) for holding in sorted(root.glob(f"{_HOLDING_PREFIX}*")) if _is_plain_dir(holding)
                for old in sorted(holding.iterdir()) if _record(old) is not None]
    except OSError:
        logger.warning("could not look for interrupted skill updates", exc_info=True)
        return restored
    for holding, old in left:
        target = root / old.name
        try:
            if target.exists() or target.is_symlink():
                shutil.rmtree(old)
            else:
                # H346: this closes the cut-short update's entry too; unrecorded, it waits for the next start.
                with mutation_ledger.mutation(target, "undo_interrupted_update", actor="nerva"):
                    _publish_stage_no_replace(old, target)
                restored.append(target.name)
                logger.warning("an interrupted update of skill %s was undone", target.name)
            with contextlib.suppress(OSError):
                holding.rmdir()                  # it stays when it holds something else
        except OSError:
            logger.warning("could not finish an interrupted update of skill %s", target.name, exc_info=True)
    return restored


def recorded_source(skills_dir: Path, slug: str) -> tuple[str, str]:
    """``(repository, folder)`` the installed ``slug`` came from, or :class:`UpdateRefused`."""
    from .taps import valid_repo

    target = Path(skills_dir) / slug
    if not target.exists() and not target.is_symlink():
        raise _not_installed(slug)
    record = _record(target)
    if record is not None and record.get("source_catalog"):
        raise UpdateRefused("catalog_skill", f"'{slug}' comes from the hub's own catalog, which holds one commit; "
                                             f"run nerva skills update {slug} without --commit")
    if record is not None and record.get("source_origin"):
        raise UpdateRefused("no_repository", f"'{slug}' comes from {record['source_origin']}, which has no commits to "
                                             "name; add that address again as a source to approve what it serves now, "
                                             f"then run nerva skills update {slug}")
    if record is None or not valid_repo(record.get("source_repository")):
        raise UpdateRefused("no_source", f"'{slug}' was not installed from a pinned repository; it was left as it is")
    return record["source_repository"], _folder(record)


def prepare(skills_dir: Path, slug: str, *, repo: str, commit: str, expected_commit: str, folder: str = "",
            force: bool = False) -> UpdatePlan:
    """The checked plan for ``slug``, or :class:`UpdateRefused`. Reads only."""
    plan = UpdatePlan(target=Path(skills_dir) / slug, repo=repo, commit=commit,
                      previous_commit=expected_commit, folder=folder, force=force)
    plan.verify()
    return plan


__all__ = ["BACKUP_PARTS", "UpdatePlan", "UpdateRefused", "choose", "list_opted_out", "opted_out", "prepare",
           "recorded_source", "recover_interrupted", "refuse_opted_out"]
