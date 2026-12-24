"""H343: a project's own skills, active in the sessions that work in it once the owner trusts it.

A checkout may carry skills in ``.nerva/skills``, ``.hermes/skills`` or ``.agents/skills``
(:data:`SKILL_DIRS`, the first wins a name). They are read only when both hold:

* **The session works in the project.** The turn's working directory (the default project
  directory, the session's worktree, the editor's folder or the board task's workspace) lies
  in it: its nearest folder holding ``.git`` within the file roots, or the working
  directory itself when there is none. A guest's turn, and any turn without a working
  directory, has none.
* **The owner trusts that project** (:class:`ProjectTrustStore`): one decision for each
  repository, made by its owner on the Skills page or with ``nerva skills project trust``. It is
  bound to the folder's real path and to the address its ``origin`` remote had, so another
  repository put in the same place asks again. A worktree git itself made of a trusted
  repository is covered; a folder that only claims to be one is not.

Trust is not a review of the bytes, and they change with every pull. So every turn reads the
skill folders again and anything that is not byte for byte what loaded before goes through
the loader's own checks and the package scan (:mod:`agents.core.skills.load_check`) before it
is offered: a dangerous skill is refused, a doubtful one waits until the owner approves that
exact content, and code (``main.py``) is imported only from content the owner approved or
signed. An approval is a row in the hub's own approval registry; nothing is written into the
project.

The skills join the loader's registry only in a view made for the turn (:func:`turn_view`),
where one takes the place of an installed skill of its name and is marked ``[project]``.
The registry itself, the curator, the usage counts and the installs never see them.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.core.paths import data_path
from agents.core.persistence import JsonStore

from . import signing
from .approval import SkillApprovalStoreError, _process_registry_lock, _registry_lock

logger = logging.getLogger("jarvis.skills.project")

SKILL_DIRS = (".nerva/skills", ".hermes/skills", ".agents/skills")
MAX_SKILLS = 64                          # folders read of one project
MAX_SKILL_FILES = 500
MAX_SKILL_BYTES = 8 * 1024 * 1024        # a larger folder is not read at all
MAX_PROJECT_BYTES = 32 * 1024 * 1024     # all of one project's skills, read again for every turn
MAX_FOLDERS = 256                        # skill folders named to the owner
#: How long one turn may spend on checking new content; the rest is checked by the next one.
TURN_SECONDS = 20.0
REVIEW_SECONDS = 60.0                    # the same for the owner's look at a project not trusted yet
MAX_SEEN = 32
MAX_CACHED = 8

TOO_MANY, LOAD_FAILED = "too_many", "load_failed"
TOO_LARGE, LINKED, UNREADABLE, NOT_CHECKED, SHADOWED = "too_large", "linked", "unreadable", "not_checked", "shadowed"
NEEDS_APPROVAL, SWITCHED_OFF, MARKED_PENDING = "needs_approval", "switched_off", "marked_pending"
#: States :meth:`SkillLoader.catalog_gate` names.
UNTRUSTED, DISABLED, UNSUPPORTED = "untrusted", "disabled", "unsupported"
STATE_TEXT = {
    TOO_LARGE: f"the folder holds more than {MAX_SKILL_FILES} files or {MAX_SKILL_BYTES // (1024 * 1024)} MB; it is not read",
    TOO_MANY: f"the project has more than {MAX_SKILLS} skills or {MAX_PROJECT_BYTES // (1024 * 1024)} MB of them; "
              "the rest is not read",
    LOAD_FAILED: "its code (main.py) failed when it was loaded; the hub's log has the error",
    LINKED: "the folder, or something in it, is a link or a special file; it is not read",
    UNREADABLE: "the skill could not be read",
    NOT_CHECKED: "it is not checked yet: the next message in this project goes on with it",
    SHADOWED: "another skill of this project has the same name and is used",
    NEEDS_APPROVAL: "it has code (main.py), which needs your approval before the skill can load",
    SWITCHED_OFF: "your load set leaves it out",
    MARKED_PENDING: "the project itself marks it as awaiting review: it loads once its PENDING_REVIEW file is gone",
    UNTRUSTED: "its SKILL.sig does not match its files: approve these files, or remove that file",
    DISABLED: "you switched a skill of this name off",
    UNSUPPORTED: "it is for another operating system",
}


# ── which project a folder is in ─────────────────────────────────────────────

def project_root(folder: Path, floor: Path | None = None) -> Path:
    """The project ``folder`` is in: the nearest folder at or above it that holds ``.git``,
    not above ``floor``, else ``folder`` itself."""
    folder = Path(folder).resolve()
    floor = Path(floor).resolve() if floor is not None else None
    for here in (folder, *folder.parents):
        if (here / ".git").exists():
            return here
        if here == floor:
            break
    return folder


def _short_text(path: Path, limit: int = 64 * 1024) -> str:
    """The start of a plain file, else ``""`` (a pipe in its place would never answer)."""
    try:
        if not path.is_file():
            return ""
        with path.open("rb") as handle:
            return handle.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def _git_dir(root: Path) -> Path | None:
    """The common ``.git`` folder of the checkout at ``root``. For a linked worktree only when
    the repository it names lists that worktree itself: the ``.git`` file is text in the
    folder, and a folder must not be able to claim another repository's trust. A ``.git``
    that is a link to a folder is such a claim too."""
    marker = root / ".git"
    if marker.is_dir():
        return None if signing._is_link_like(marker) else marker.resolve()
    text = _short_text(marker, 4096).strip()
    if not text.startswith("gitdir:"):
        return None
    try:
        own = (root / text[len("gitdir:"):].strip()).resolve()
        if own.parent.name != "worktrees":
            return None
        listed = _short_text(own / "gitdir", 4096).strip()
        if not listed or (own / listed).resolve() != marker.resolve():
            return None
        common = own.parent.parent
        return common if common.is_dir() else None
    except (OSError, ValueError):
        return None


def trust_anchor(root: Path) -> Path:
    """The folder whose trust covers the project at ``root``: the main checkout for a worktree
    of it, else ``root``."""
    common = _git_dir(root)
    return common.parent if common is not None and common.name == ".git" else root


_ORIGIN = re.compile(r'^\s*\[\s*remote\s+"origin"\s*\]\s*$', re.IGNORECASE)
_URL = re.compile(r"^\s*url\s*=\s*(.+?)\s*$", re.IGNORECASE)


def _config_dir(root: Path) -> Path | None:
    """Where the repository at ``root`` keeps its config. A submodule names a folder of its
    own; what that says is only compared with what it said when the owner trusted it."""
    if (root / ".git").is_dir():
        return root / ".git"
    common = _git_dir(root)
    text = _short_text(root / ".git", 4096).strip() if common is None else ""
    return root / text[len("gitdir:"):].strip() if text.startswith("gitdir:") and "\x00" not in text else common


def origin_id(root: Path) -> str:
    """A hash of the address of the repository's ``origin`` remote, ``""`` without one (the
    address itself can hold a user name or a key, so it is not kept)."""
    common = _config_dir(root)
    inside = False
    for line in _short_text(common / "config").splitlines() if common is not None else ():
        if line.lstrip().startswith("["):
            inside = bool(_ORIGIN.match(line))
        elif inside and (hit := _URL.match(line)):
            return hashlib.sha256(hit.group(1).encode("utf-8")).hexdigest()
    return ""


# ── the owner's decision ─────────────────────────────────────────────────────

class ProjectTrustStore(JsonStore):
    """The projects the owner trusts, beside the skill approvals and outside every project. A
    registry that cannot be read trusts nothing and is never written over."""

    _VERSION = 1

    def __init__(self, path: str | Path | None = None) -> None:
        path = Path(path or data_path("security", "skill_projects.json"))
        self._projects_lock = _registry_lock(path)
        self._records: dict[str, dict] = {}
        super().__init__(path)

    def _deserialize(self, raw: Any) -> None:
        """Every method reads the file itself, under the lock (:meth:`_read`)."""

    def _serialize(self) -> dict[str, Any]:
        return {"version": self._VERSION, "projects": self._records}

    def _read(self) -> bool:
        self._records = {}
        if not self.path.exists():
            return True
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return False
        records = raw.get("projects") if isinstance(raw, dict) and raw.get("version") == self._VERSION else None
        if not isinstance(records, dict):
            return False
        self._records = {root: dict(row) for root, row in records.items() if isinstance(row, dict)}
        return True

    def _change(self, change) -> Any:
        with self._projects_lock, _process_registry_lock(self.path):
            if not self._read():
                raise SkillApprovalStoreError("the list of trusted projects cannot be read; it is not changed")
            answer = change()
            self._save()
            return answer

    def trust(self, root: Path) -> dict:
        anchor = trust_anchor(Path(root).resolve())
        row = {"origin": origin_id(anchor), "trusted_at": datetime.now(UTC).isoformat()}
        self._change(lambda: self._records.__setitem__(str(anchor), row))
        return {"root": str(anchor), **row}

    def untrust(self, root: Path) -> bool:
        """End the trust of the project ``root`` is, or is a worktree of; also of a folder that is gone."""
        names = {str(Path(root)), str(Path(root).resolve()), str(trust_anchor(Path(root).resolve()))}
        # Counted, so that every name is taken out and not only the first one found.
        return self._change(lambda: sum(self._records.pop(name, None) is not None for name in names) > 0)

    def rows(self) -> dict[str, dict]:
        """Every trusted project's record by its root; ``{}`` when the registry cannot be read."""
        with self._projects_lock, _process_registry_lock(self.path):
            if not self._read():
                logger.warning("the list of trusted projects cannot be read; no project is trusted")
            return dict(self._records)

    def state(self, root: Path) -> str:
        """``trusted``, ``changed`` (trusted, but another repository is there now) or ``untrusted``."""
        anchor = trust_anchor(Path(root).resolve())
        row = self.rows().get(str(anchor))
        if row is None:
            return "untrusted"
        return "trusted" if row.get("origin") == origin_id(anchor) else "changed"


# ── reading a project's skills ───────────────────────────────────────────────

@dataclass
class ProjectSkills:
    """What a trusted project offers now: the skills that may be used, by name, and one row for
    every skill folder, with the reason when it may not."""

    root: str
    skills: dict[str, Any] = field(default_factory=dict)
    rows: list[dict] = field(default_factory=list)


def _measure(folder: Path) -> int | None:
    """The bytes in ``folder``, or None when it is too large to read (:data:`TOO_LARGE`)."""
    files = size = 0
    pending = [folder]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                else:
                    size += entry.stat(follow_symlinks=False).st_size
                files += 1
                if files > MAX_SKILL_FILES or size > MAX_SKILL_BYTES:
                    return None
    return size


class _Allowance:
    """How much of one project may be read in one go, over all its skills."""

    def __init__(self) -> None:
        self.folders, self.bytes = MAX_SKILLS, MAX_PROJECT_BYTES

    def refuses(self, folder: Path) -> str:
        """``""`` when ``folder`` may be read, else its state."""
        self.folders -= 1
        if self.folders < 0:
            return TOO_MANY
        size = _measure(folder)
        if size is None:
            return TOO_LARGE
        self.bytes -= size
        return TOO_MANY if self.bytes < 0 else ""


def skill_folders(root: Path) -> list[tuple[str, Path | None]]:
    """The skill folders of the project at ``root`` in reading order, as ``(path in the
    project, folder)``; the folder is None for one reached through a link."""
    out: list[tuple[str, Path | None]] = []
    for relative in SKILL_DIRS:
        base = root
        linked = False
        for part in relative.split("/"):
            base = base / part
            linked = linked or (base.exists() and signing._is_link_like(base))
        if linked:
            out.append((relative, None))
            continue
        try:
            children = sorted(base.iterdir()) if base.is_dir() else []
        except OSError:
            continue
        for child in children:
            name = f"{relative}/{child.name}"
            if signing._is_link_like(child):
                out.append((name, None))
            elif child.is_dir() and (child / "SKILL.md").exists():
                out.append((name, child))
    return out[:MAX_FOLDERS]


class ProjectReader:
    """Reads trusted projects for one :class:`SkillLoader`. A skill whose bytes, approval and
    settings are what they were keeps its loaded object; anything else is loaded anew."""

    def __init__(self, approvals) -> None:
        self._approvals = approvals
        self._lock = threading.Lock()
        self._kept: OrderedDict[str, dict[str, tuple[tuple, Any]]] = OrderedDict()

    def holds(self, skill: Any) -> bool:
        """Whether ``skill`` is still what its project's last reading gave."""
        kept = self._kept.get(getattr(skill, "project", ""), {})
        return any(known is skill for _, known in kept.values())

    def forget(self, root: str) -> None:
        with self._lock:
            self._kept.pop(root, None)

    def read(self, root: Path) -> ProjectSkills:
        from agents.core import load_set

        root = Path(root).resolve()
        found = ProjectSkills(str(root))
        deadline, allowance = time.monotonic() + TURN_SECONDS, _Allowance()
        lists = load_set.declared("skills")
        with self._lock:
            before = self._kept.get(str(root), {})         # what another session uses stays current
            kept: dict[str, tuple[tuple, Any]] = {}
            for relative, folder in skill_folders(root):
                skill, state = None, LINKED
                if folder is not None:
                    try:
                        state = allowance.refuses(folder)
                        if not state:
                            skill, state = self._skill(root, relative, folder, lists, before.get(relative), kept,
                                                       deadline)
                    except signing.SkillSigningMisconfigured:
                        raise
                    except Exception:
                        logger.warning("project skill %s could not be read", folder, exc_info=True)
                        state = UNREADABLE
                row = _row(relative, skill, state)
                if not row["state"] and row["name"] in found.skills:
                    row.update(state=SHADOWED, reason=STATE_TEXT[SHADOWED])
                elif not row["state"]:
                    found.skills[skill.name] = skill
                found.rows.append(row)
            self._kept[str(root)] = kept
            self._kept.move_to_end(str(root))
            while len(self._kept) > MAX_CACHED:
                self._kept.popitem(last=False)
        return found

    def _skill(self, root: Path, relative: str, folder: Path, lists: dict, before, kept: dict, deadline: float):
        from .load_check import package_files
        from .loader import SkillLoader
        from .package_scan import package_sha256

        try:
            snapshot = signing.source_snapshot(folder)
        except signing.SkillSourceSnapshotError:
            return None, LINKED
        key = (package_sha256(package_files(folder, snapshot)),
               self._approvals.approved_snapshot(folder, snapshot=snapshot) is not None,
               signing.signing_key_configured(), json.dumps(lists, sort_keys=True))
        if before is not None and before[0] == key and before[1].hold not in _TRY_AGAIN:
            kept[relative] = before
            return before[1], ""
        if time.monotonic() > deadline:
            return None, NOT_CHECKED
        reader = SkillLoader(approval_store=self._approvals)
        reader.project_root = str(root)
        reader._load_lists, reader._staging_discovery = lists, True
        reader._load_skill(folder, discovery_root=folder.parent)
        skill = next(iter(reader.skills.values()), None)
        if skill is None:
            return None, SWITCHED_OFF if reader.discovery_load_set_skipped else UNREADABLE
        if skill.source_fingerprint not in (None, snapshot.fingerprint):
            return None, NOT_CHECKED                       # written to between the two readings
        if key[1] and skill.owner_vouched:
            # The owner approved these bytes; a SKILL.sig the project ships says nothing more.
            skill.trusted, skill.signature_reason = True, "approved"
        kept[relative] = (key, skill)
        return skill, ""


_TRY_AGAIN = frozenset({"unscanned", "pending_scan"})


def _row(relative: str, skill: Any, state: str) -> dict:
    from .load_check import HOLD_TEXT
    from .loader import SkillLoader

    if skill is not None and not state:
        if skill.hold:
            state = skill.hold
        elif skill.sandboxed:
            state = (MARKED_PENDING if (Path(skill.path) / "PENDING_REVIEW").exists()
                     else LOAD_FAILED if skill.owner_vouched else NEEDS_APPROVAL)
        else:
            gate = SkillLoader.catalog_gate(skill)
            state = gate if gate in (UNTRUSTED, DISABLED, UNSUPPORTED) else ""
    return {"path": relative, "name": skill.name if skill is not None else relative.rsplit("/", 1)[-1],
            "description": skill.description if skill is not None else "", "state": state,
            "reason": STATE_TEXT.get(state) or HOLD_TEXT.get(state, ""),
            "approved": bool(getattr(skill, "owner_vouched", False)),
            "verdict": (getattr(skill, "scan", None) or {}).get("verdict", ""),
            "fingerprint": getattr(skill, "source_fingerprint", None)}


def reader_of(loader: Any) -> ProjectReader:
    """The one reader of ``loader`` (its views share it)."""
    owner = installed_loader(loader)
    with _READERS:
        reader = getattr(owner, "_project_reader", None)
        if reader is None:
            reader = owner._project_reader = ProjectReader(owner._approval_store)
        return reader


_READERS = threading.Lock()


# ── the turn ─────────────────────────────────────────────────────────────────

_TURN: contextvars.ContextVar = contextvars.ContextVar("nerva_project_skills", default=None)
#: Projects with skills that sessions worked in while they were not trusted, newest last.
_SEEN: OrderedDict[str, int] = OrderedDict()
_SEEN_LOCK = threading.Lock()


def bind_turn() -> contextvars.Token:
    """Open a turn: it has no project's skills until :func:`set_turn`."""
    return _TURN.set(None)


def reset_turn(token: contextvars.Token) -> None:
    _TURN.reset(token)


def set_turn(found: ProjectSkills | None) -> None:
    _TURN.set(found)


def current() -> ProjectSkills | None:
    return _TURN.get()


def working_folder(folder: Path | str | None, default: Any = "") -> tuple[Path, Path]:
    """Where a session works, and the file root it lies in (the project is not looked for
    above that, nor above a board task's workspace outside the roots): ``folder`` when it has one of its own, else the default project directory,
    as the project's convention files are found (:func:`project_context.start_dir`)."""
    from agents.core import project_context
    from agents.core.file_tools import FileScope

    scope = FileScope.from_env()
    place = Path(folder) if folder else project_context.start_dir(scope, default)
    return place, scope.root_for(place) or place


def read_for(loader: Any, folder: Path | str | None, default: Any = "") -> ProjectSkills | None:
    """The skills a session has from the project it works in (:func:`working_folder`), or
    None. Reads and scores files: call it off the event loop."""
    from agents.core import safe_mode

    if loader is None:
        return None
    try:
        place, floor = working_folder(folder, default)
        root = project_root(place, floor)
        folders = skill_folders(root)
        if not folders:
            return None
        if safe_mode.enabled():
            safe_mode.note("owner_skills")
            return None
        state = ProjectTrustStore().state(root)
        if state != "trusted":
            _note_seen(root, len(folders), state)
            return None
        return reader_of(loader).read(root)
    except Exception:
        logger.warning("the skills of the project at %s could not be read; none is used", folder or "the default place", exc_info=True)
        return None


def _note_seen(root: Path, count: int, state: str) -> None:
    key = str(root)
    with _SEEN_LOCK:
        new = key not in _SEEN
        _SEEN[key] = count
        _SEEN.move_to_end(key)
        while len(_SEEN) > MAX_SEEN:
            _SEEN.popitem(last=False)
    if new:
        logger.info("The project at %s holds %d skill(s) and is %s: none is loaded", key, count,
                    "not trusted" if state == "untrusted" else "another repository than the one you trusted")


def seen() -> list[str]:
    with _SEEN_LOCK:
        return list(_SEEN)


def installed_loader(loader: Any) -> Any:
    """The hub's own loader behind a turn's view; ``loader`` itself when it is no view."""
    return loader.view_of if getattr(loader, "project_names", None) else loader


def is_current(loader: Any, skill: Any) -> bool:
    """Whether ``skill`` is still loaded: in the registry, or in its project's last reading."""
    owner = installed_loader(loader)
    if getattr(skill, "project", ""):
        return reader_of(owner).holds(skill)
    return getattr(owner, "skills", {}).get(skill.name) is skill


def turn_view(loader: Any) -> Any:
    """``loader`` with the current turn's project skills over its own, or ``loader`` itself
    when the turn has none. A view is for reading: an install, an edit and a curator pass
    are made on the loader."""
    found = current()
    if found is None or not found.skills or loader.view_of is not None:
        return loader
    from .bundles import slugify

    # A name counts as the same when both are typed the same (/my-skill), so none is ambiguous.
    taken = {slugify(name) for name in found.skills} - {""}
    view = copy.copy(loader)
    view.skills = {**{name: s for name, s in loader.skills.items() if slugify(name) not in taken}, **found.skills}
    view.project_names, view.view_of = frozenset(found.skills), loader
    return view


# ── what the owner sees and decides ──────────────────────────────────────────

class ProjectRefused(ValueError):
    """An owner's request that cannot be done: ``reason`` is a stable code."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _grant_refusal(root: str) -> str:
    """Trusting a project widens what may be loaded, so it crosses the action kernel as a
    ``permission.grant``: ``""`` to proceed (the caller is the owner deciding), else why not."""
    from agents.core.acquisition.promotion import cross_skill_gate
    from agents.core.kernel import Action, kernel_enabled

    def gate(payload: dict) -> str:
        if not kernel_enabled():
            return "queue"
        from agents.core.app_state import get_orch
        from agents.core.kernel.binding import make_action_kernel

        decide = make_action_kernel(get_orch())
        if decide is None:
            return "queue"
        return decide(Action(kind="permission.grant", agent="jarvis", title="Trust a project's skills",
                             payload=payload)).verdict.value

    return cross_skill_gate(gate, {"kind": "permission.grant", "surface": "skills", "key": f"project:{root}",
                                   "scope": "always", "requested_by": "owner", "risk_tier": 3, "reversible": True,
                                   "approval_mode": "owner"})


def _existing(root: str) -> Path:
    path = Path(str(root or "")).expanduser()
    if not str(root or "").strip() or "\x00" in str(root) or not path.is_absolute():
        raise ProjectRefused("bad_path", "name the project by its full path")
    if not path.is_dir():
        raise ProjectRefused("not_found", "there is no folder at that path")
    return _project_named(path)


def _project_named(path: Path) -> Path:
    """The project the owner means by the folder ``path``: the one a session that works there
    has (:func:`working_folder`), so not one above the file roots. A folder outside them
    that has skills is itself the project; any other one names the project above it. What
    is trusted by its own path keeps that name, whatever it holds now."""
    from agents.core.file_tools import FileScope

    path = path.resolve()
    if str(path) in ProjectTrustStore().rows():
        return path
    floor = FileScope.from_env().root_for(path)
    return path if floor is None and skill_folders(path) else project_root(path, floor)


def describe(loader: Any, root: Path, *, read: bool = True) -> dict:
    """One project as the owner sees it. An untrusted one is scored too (nothing of it is
    loaded), so the decision can be made on what it holds."""
    store = ProjectTrustStore()
    state = store.state(root)
    row = store.rows().get(str(trust_anchor(root)), {})
    out = {"root": str(root), "covers": str(trust_anchor(root)), "trust": state,
           "trusted_at": row.get("trusted_at", ""), "exists": root.is_dir(), "skills": []}
    if not out["exists"]:
        return out
    if read and state == "trusted":
        out["skills"] = reader_of(loader).read(root).rows
    else:
        deadline, allowance = time.monotonic() + REVIEW_SECONDS, _Allowance()
        out["skills"] = [_untrusted_row(relative, folder,
                                        allowance if read and time.monotonic() < deadline else None)
                         for relative, folder in skill_folders(root)]
    return out


def _untrusted_row(relative: str, folder: Path | None, allowance: _Allowance | None = None) -> dict:
    """The row of a skill nothing is loaded of; scored only with an ``allowance``."""
    from . import package_scan
    from .load_check import package_files

    state = LINKED if folder is None else ""
    row = {"path": relative, "name": relative.rsplit("/", 1)[-1], "description": "", "state": "not_trusted",
           "reason": "its project is not trusted", "approved": False, "verdict": "", "fingerprint": None}
    if folder is not None and allowance is None:
        return row
    try:
        state = state or allowance.refuses(folder)
        if state:
            return {**row, "state": state, "reason": STATE_TEXT[state]}
        snapshot = signing.source_snapshot(folder)
        scan = package_scan.with_reviews(package_scan.attested_scan(package_files(folder, snapshot)))
        return {**row, "verdict": scan.verdict, "fingerprint": snapshot.fingerprint}
    except Exception:
        logger.warning("project skill %s could not be scored", folder, exc_info=True)
        return {**row, "state": UNREADABLE, "reason": STATE_TEXT[UNREADABLE]}


def overview(loader: Any, default: Any = "") -> list[dict]:
    """Every trusted project, every project with skills a session worked in, and the default
    project directory's, in that order; one row for each decision, so not one for every
    worktree of a repository. A worktree is named itself: its main checkout may hold none."""
    roots = [*ProjectTrustStore().rows(), *reversed(seen())]
    with contextlib.suppress(Exception):
        roots.append(str(project_root(*working_folder(None, default))))
    out, covered = [], set()
    for root in dict.fromkeys(roots):
        item = describe(loader, Path(root), read=False)
        if item["covers"] not in covered and (item["skills"] or item["trust"] != "untrusted"):
            covered.add(item["covers"])
            out.append({**item, "skills": len(item["skills"])})
    return out


def view(loader: Any, root: str) -> dict:
    """:func:`describe` of the project at ``root``."""
    return describe(loader, _existing(root))


def trust(loader: Any, root: str) -> dict:
    """The owner trusts the project at ``root`` (or the project a folder of it is in)."""
    found = _existing(root)
    if not skill_folders(found):
        raise ProjectRefused("no_skills", "that project has no skills in " + ", ".join(SKILL_DIRS))
    refused = _grant_refusal(str(trust_anchor(found)))
    if refused:
        raise ProjectRefused(refused, "the action kernel refused it: nothing is trusted")
    row = ProjectTrustStore().trust(found)
    with _SEEN_LOCK:
        _SEEN.pop(str(found), None)
    logger.info("The owner trusts the skills of the project at %s", row["root"])
    return describe(loader, found)


def untrust(loader: Any, root: str) -> bool:
    """End the trust of a project, and the approvals given to its skills. The next turn has
    none of them."""
    path = Path(str(root or ""))
    if not path.is_absolute():
        raise ProjectRefused("bad_path", "name the project by its full path")
    if path.is_dir():
        path = _project_named(path)
    ended = ProjectTrustStore().untrust(path)
    if ended:
        for place in _places(path):
            for relative in SKILL_DIRS:                    # also of a skill that is not there now
                loader._approval_store.revoke_under(place / relative)
            reader_of(loader).forget(str(place))
        logger.info("The owner ended the trust of the project at %s", path)
    return ended


def _places(path: Path) -> set[Path]:
    """The folders one trust covers: the project, and every worktree its repository lists."""
    anchor = trust_anchor(path)
    out = {path, anchor}
    with contextlib.suppress(OSError):
        for listed in (anchor / ".git" / "worktrees").glob("*/gitdir"):
            text = _short_text(listed, 4096).strip()
            if text and "\x00" not in text:
                out.add((listed.parent / text).resolve().parent)
    return out


def held_answer(text: Any, *, taken: Callable[[str], bool]) -> str:
    """The answer to ``/<name>`` when the turn's project has a skill of that name which is not
    used, with the reason; ``""`` when ``text`` names none or a command (``taken``)."""
    from .bundles import slugify

    found = current()
    match = re.match(r"\s*/([\w-]{1,64})(?:\s|$)", text) if isinstance(text, str) and found is not None else None
    if match is None or taken(match.group(1).lower()):
        return ""
    row = next((row for row in found.rows if row["state"] and slugify(row["name"]) == slugify(match.group(1))), None)
    return "" if row is None else (f"The project's skill {row['name']} is not used: {row['reason']}. "
                                   "Nothing was sent to the model.")


def _skill_folder(root: str, relative: str, *, trusted: bool = True) -> tuple[Path, Path]:
    found = _existing(root)
    if trusted and ProjectTrustStore().state(found) != "trusted":
        raise ProjectRefused("not_trusted", "trust the project first")
    folder = dict(skill_folders(found)).get(relative)
    if folder is None:
        raise ProjectRefused("not_found", "that project has no such skill folder")
    if _measure(folder) is None:
        raise ProjectRefused(TOO_LARGE, STATE_TEXT[TOO_LARGE])
    return found, folder


def skill_detail(loader: Any, root: str, relative: str) -> dict:
    """Every file of one skill of a project, for the owner's review, also before it is trusted."""
    found, folder = _skill_folder(root, relative, trusted=False)
    row = (next((r for r in reader_of(loader).read(found).rows if r["path"] == relative), {})
           if ProjectTrustStore().state(found) == "trusted" else _untrusted_row(relative, folder))
    detail = loader.review_detail(folder)
    return {**detail, **{k: row[k] for k in ("path", "name", "description", "state", "approved") if k in row},
            "review_note": row.get("reason", ""), "root": str(found)}


def approve_skill(loader: Any, root: str, relative: str, fingerprint: str) -> dict:
    """The owner approves exactly the reviewed bytes of one project skill: a doubtful one
    may load, and its code may be imported. Refused for a dangerous one and for any other
    bytes than the reviewed ones. Nothing is written into the project."""
    from . import package_scan
    from .load_check import package_files

    found, folder = _skill_folder(root, relative)
    try:
        snapshot = signing.source_snapshot(folder)
        if snapshot.fingerprint != fingerprint:
            raise ProjectRefused("reviewed_source_changed", "the skill changed since you opened it: review it again")
        admission = package_scan.admit(package_files(folder, snapshot), name=relative.rsplit("/", 1)[-1],
                                       source="project", trust=package_scan.OWNER_REVIEWED)
    except package_scan.PackageRefused as exc:
        why = f": {package_scan.refusal_text(exc.scan.as_dict())}" if exc.reason == "scan_dangerous" and exc.scan else ""
        raise ProjectRefused(exc.reason, f"the package check or the action kernel refused it{why}") from exc
    except OSError as exc:
        raise ProjectRefused("reviewed_source_unavailable", "the skill's files could not be read") from exc
    try:
        loader._approval_store.approve(folder, snapshot=snapshot)
        admission.placed("approved")
    finally:
        admission.close()
    return next((r for r in reader_of(loader).read(found).rows if r["path"] == relative), {})
