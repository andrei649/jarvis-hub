"""batch.py — several skills edited in one atomic, rolled-back-on-failure call (H665).

Hermes's ``skill_manage`` takes one ``operations`` array — ``create``, ``patch``,
``write_file``, ``remove_file``, ``delete`` — across any number of skills and applies it
atomically: "any failure rolls every touched skill back". A ``create`` must come before
that skill's other operations. A ``delete`` is its skill's only operation, and it shares
the batch with the edits to other skills (H330): ``absorbed_into`` names the skill that
takes the deleted one's place, and the references to the deleted one are migrated or
reported (:mod:`skills.references`) — another skill's ``related_skills`` is rewritten on
its staging copy, a bundle's member when the batch lands, the rest are listed under
``references``. Nerva offers the same batch two ways, both through :func:`run_batch`:

* the owner, directly: ``POST /api/skills/batch`` (admin), with ``dry_run`` to see the
  diffs first;
* the model, governed: ``skill_propose {operations}`` checks the batch with a dry run here
  (a failing operation comes back with a teaching payload the model corrects from), then
  records it in :class:`SkillBatchStore` with one approval card. Only the owner's decision
  on that card applies it (``routers/actions.py``), against the trees it was checked on.

How a batch lands. Every operation is applied, in order, to a *staging copy* of each
touched skill, beside the live folder (same filesystem, so a rename is atomic). Nothing
live is touched until every operation succeeded and every resulting SKILL.md passes the
H350 check and keeps its skill's name. Then the live folders are swapped for their staged
copies one rename at a time; any failure in the swap — or in renewing a signature or an
owner approval the old bytes had — renames every already-swapped folder back, so a partial
batch is never observable. The replaced folders go to an archive (reversible), the loader
reloads what changed and forgets what was deleted. A bundle rewritten for an absorbed
skill is part of the same apply: if its write fails, the bundles already rewritten get
their old bytes back and every swapped folder is renamed back.

Governance (H330). Before any folder moves the batch crosses the action kernel: a delete
crosses ``skill.install`` (the gate an install crosses,
:func:`acquisition.promotion.make_skill_install_kernel_gate`), and every other write — a
create, a patch, a supporting file, a related_skills migration, a bundle rewrite — crosses
``skill.generation`` (:func:`acquisition.promotion.make_skill_generation_kernel_gate`). A
DENY, or a gate that fails, refuses the whole batch. A ``create`` also passes the
``skill.generation`` contract ``generate_skill`` passes. A skill awaiting the owner's review
(CDX-8 quarantine) is never edited, migrated or made the absorbing skill. On the governed
path a skill or bundle the review showed rewritten must still be as it was (else
``skill_batch_drifted``), and a bundle member the agent may not see is counted, never named.

A consolidation (H348, :data:`CONSOLIDATION_ORIGIN`) is applied ``strict``: a skill is
retired only once none of the places read for references names it (:mod:`skills.references`;
:mod:`skills.stored_text` lists what is not read). The batch then lands in this order: a copy of
every folder and bundle it touches goes to the archive and the record says so; the umbrella
and the edited skills are swapped in; the bundles and the scheduled jobs are moved to the
umbrella; the umbrella is loaded and every reference is read again; only then do the absorbed
folders leave. A reference found anywhere on the way puts everything back
(:func:`blocking`). :mod:`skills.umbrella` undoes an applied one.

The package check (H332). Each staged folder is scored whole (:mod:`skills.package_scan`)
before anything moves, in the dry run too: a dangerous one refuses the batch, whoever sent
it, and what was found in the others is in the diffs' ``scan``, on the card and in the
kernel's payload. A referring skill the check refuses is left out of a migration.

The failing operation's answer teaches: ``failed_op`` (its index, action, skill and file),
``hints`` (what to change), and ``file_preview`` (the file as the batch had left it at that
point, with line numbers, around the place that failed).
"""

from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import logging
import os
import posixpath
import re
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agents.core.persistence import JsonStore

from . import mutation_ledger

logger = logging.getLogger("jarvis.skills.batch")

CARD_TOOL = "skill.batch_proposal"
#: H348: a batch the consolidation analysis proposed. It retires a skill only when every
#: reference to it was moved.
CONSOLIDATION_ORIGIN = "agent:consolidation"
ACTIONS = ("create", "patch", "write_file", "remove_file", "delete")
MAX_OPS = 20
MAX_SKILL_MD_CHARS = 100_000
MAX_FILE_BYTES = 1_048_576
ALLOWED_SUBDIRS = ("references", "templates", "scripts", "assets")
MAX_NAME = 64
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
OP_FIELDS = ("name", "action", "content", "old_string", "new_string", "replace_all", "file_path",
             "file_content", "absorbed_into")
_FIELDS_BY_ACTION = {
    "create": {"content"},
    "patch": {"content", "old_string", "new_string", "replace_all", "file_path"},
    "write_file": {"file_path", "file_content"},
    "remove_file": {"file_path"},
    "delete": {"absorbed_into"},
}
_SKILL_FILE = "SKILL.md"
PREVIEW_LINES = 40
PREVIEW_CHARS = 4000
#: The ledger keeps each file's diff whole up to this many characters: room for the change of
#: any file the validators allow (old and new each up to MAX_FILE_BYTES, one marker a line).
#: Past it only lines the change does not add may be cut unrefused (review-H665 r3).
MAX_DIFF_CHARS = 4 * MAX_FILE_BYTES + 4096
#: Batches never overlap within a process: one batch's swap is never another's base.
_BATCH_LOCK = threading.Lock()
#: The swap's rename; tests replace it to fail at a chosen step.
_rename = os.rename


class BatchError(Exception):
    """One refusal, with what the model needs to correct it."""

    def __init__(self, reason: str, detail: str, *, index: int | None = None, op: dict | None = None,
                 hints: list[str] | None = None, preview: dict | None = None, extra: dict | None = None):
        super().__init__(detail)
        self.reason, self.detail, self.index, self.op = reason, detail, index, op
        self.hints = list(hints or [])
        self.preview = preview
        self.extra = dict(extra or {})

    def payload(self, *, rolled_back: list[str] | None = None) -> dict:
        out: dict[str, Any] = {"ok": False, "applied": False, "reason": self.reason, "detail": self.detail}
        if self.index is not None:
            op = self.op or {}
            out["failed_op"] = {"index": self.index, "action": op.get("action"), "name": op.get("name"),
                                **({"file_path": op["file_path"]} if op.get("file_path") else {})}
        if self.hints:
            out["hints"] = self.hints
        if self.preview:
            out["file_preview"] = self.preview
        out["rolled_back"] = list(rolled_back or [])
        out.update(self.extra)
        return out


# ── the teaching payload ─────────────────────────────────────────────────────────────

def file_preview(skill: str, rel: str, text: str, *, around: int | None = None) -> dict:
    """``text`` as numbered lines, a window of :data:`PREVIEW_LINES` around line ``around``
    (1-based; the head when None), at most :data:`PREVIEW_CHARS` characters."""
    lines = text.split("\n")
    start = 0 if around is None else max(0, around - 1 - PREVIEW_LINES // 2)
    window = lines[start:start + PREVIEW_LINES]
    shown, used = [], 0
    for offset, line in enumerate(window):
        row = f"{start + offset + 1:>4}| {line}"
        if used + len(row) + 1 > PREVIEW_CHARS:
            break
        shown.append(row)
        used += len(row) + 1
    return {"skill": skill, "path": rel, "total_lines": len(lines), "first_line": start + 1,
            "content": "\n".join(shown), "truncated": start > 0 or start + len(shown) < len(lines)}


def _closest_line(text: str, needle: str) -> tuple[int, str] | None:
    """The 1-based line of ``text`` most like the first line of ``needle``."""
    first = next((ln for ln in needle.split("\n") if ln.strip()), "")
    if not first:
        return None
    lines = text.split("\n")
    best = difflib.get_close_matches(first, lines, n=1, cutoff=0.5)
    if not best:
        stripped = [ln.strip() for ln in lines]
        best_stripped = difflib.get_close_matches(first.strip(), stripped, n=1, cutoff=0.5)
        if not best_stripped:
            return None
        index = stripped.index(best_stripped[0])
        return index + 1, lines[index]
    index = lines.index(best[0])
    return index + 1, lines[index]


# ── shape and order ──────────────────────────────────────────────────────────────────

def clean_rel(raw: Any, *, allow_skill_md: bool) -> str | None:
    """A relative POSIX path inside a skill: ``SKILL.md`` (when allowed) or a file under one
    of :data:`ALLOWED_SUBDIRS`. None when it would leave the skill or the allowed tree."""
    if not isinstance(raw, str) or not raw or len(raw) > 256 or "\\" in raw or "\x00" in raw:
        return None
    if raw.startswith("/") or not raw.isprintable():
        return None
    clean = posixpath.normpath(raw)
    if clean == _SKILL_FILE:
        return clean if allow_skill_md else None
    parts = clean.split("/")
    if len(parts) < 2 or parts[0] not in ALLOWED_SUBDIRS or any(p in ("", ".", "..") for p in parts):
        return None
    return clean


def _path_hint(action: str) -> str:
    where = ", ".join(f"{d}/" for d in ALLOWED_SUBDIRS)
    if action == "patch":
        return f"file_path is SKILL.md (the default) or a file under {where} relative to the skill's folder"
    return f"file_path is relative to the skill's folder and starts with one of {where} (e.g. references/api.md)"


def normalize(operations: Any) -> list[dict]:
    """The operations checked for shape and order; raises :class:`BatchError`."""
    if not isinstance(operations, list) or not operations:
        raise BatchError("skill_batch_empty", "operations is a list of 1 to "
                         f"{MAX_OPS} operations, each naming its skill and action",
                         hints=["a single edit is a list of one"])
    if len(operations) > MAX_OPS:
        raise BatchError("skill_batch_too_many", f"{len(operations)} operations; a batch takes at most {MAX_OPS}",
                         hints=["split the work into several batches"])
    out: list[dict] = []
    seen: dict[str, int] = {}
    deleted_at: dict[str, int] = {}
    for index, raw in enumerate(operations):
        if not isinstance(raw, dict):
            raise BatchError("skill_batch_bad_op", f"operation {index} is not an object", index=index, op={})
        op = dict(raw)
        unknown = sorted(str(k) for k in op if k not in OP_FIELDS)
        if unknown:
            hints = [f"an operation takes {', '.join(OP_FIELDS)}"]
            if "category" in unknown:
                hints.append("Nerva keeps each skill one folder deep under the skills root: leave category out")
            raise BatchError("skill_batch_unknown_field", f"operation {index} has an unknown field {unknown[0]!r}",
                             index=index, op=op, hints=hints)
        action, name = op.get("action"), op.get("name")
        if action not in ACTIONS:
            raise BatchError("skill_batch_bad_action", f"operation {index}: action is one of {', '.join(ACTIONS)}",
                             index=index, op=op)
        if not isinstance(name, str) or not name or len(name) > MAX_NAME:
            raise BatchError("skill_batch_bad_name", f"operation {index}: name is a skill name of 1 to "
                             f"{MAX_NAME} characters", index=index, op=op)
        extra = sorted(k for k in op if k not in ("name", "action") and k not in _FIELDS_BY_ACTION[action])
        if extra:
            raise BatchError("skill_batch_bad_field", f"operation {index}: {action} does not take {extra[0]!r}",
                             index=index, op=op,
                             hints=[f"{action} takes name, action"
                                    + "".join(f", {f}" for f in sorted(_FIELDS_BY_ACTION[action]))])
        _check_fields(index, op)
        if action == "create":
            if not NAME_RE.match(name):
                raise BatchError("skill_batch_bad_name", f"operation {index}: a new skill's name is lowercase "
                                 "letters, digits, '.', '_' or '-', starting with a letter or digit",
                                 index=index, op=op, hints=[f"try {re.sub(r'[^a-z0-9._-]+', '-', name.lower())!r}"])
            if name in seen:
                raise BatchError("skill_batch_create_not_first",
                                 f"operation {index} creates {name!r}, which operation {seen[name]} already "
                                 "names: a create must come before that skill's other operations",
                                 index=index, op=op,
                                 hints=[f"move the create of {name!r} to before operation {seen[name]}"])
        if name in deleted_at:
            raise BatchError("skill_batch_delete_not_alone",
                             f"operation {index} names {name!r}, which operation {deleted_at[name]} deletes: "
                             "a deleted skill takes no other operation", index=index, op=op,
                             hints=[f"drop operation {index}, or the delete of {name!r}"])
        if action == "delete":
            if name in seen:
                raise BatchError("skill_batch_delete_not_alone",
                                 f"operation {index} deletes {name!r}, which operation {seen[name]} already "
                                 "changes: a delete must be its skill's only operation", index=index, op=op,
                                 hints=[f"drop the other operations on {name!r}, or the delete"])
            deleted_at[name] = index
        seen.setdefault(name, index)
        out.append(op)
    for index, op in enumerate(out):
        new = op.get("absorbed_into")
        if op["action"] == "delete" and new in deleted_at:
            raise BatchError("skill_batch_absorbed_deleted",
                             f"operation {index}: {new!r} is deleted by operation {deleted_at[new]}, so it "
                             f"cannot absorb {op['name']!r}", index=index, op=op,
                             hints=["absorbed_into names a skill that stays: one that exists, or one this batch "
                                    "creates"])
    return out


def _check_fields(index: int, op: dict) -> None:
    action = op["action"]

    def text(field: str, *, required: bool, allow_empty: bool = False, limit: int = MAX_SKILL_MD_CHARS):
        value = op.get(field)
        if value is None:
            if required:
                raise BatchError("skill_batch_missing_field", f"operation {index}: {action} needs {field}",
                                 index=index, op=op)
            return
        if not isinstance(value, str) or (not allow_empty and not value.strip()):
            raise BatchError("skill_batch_bad_field", f"operation {index}: {field} is text"
                             + ("" if allow_empty else " that is not empty"), index=index, op=op)
        if len(value) > limit:
            raise BatchError("skill_batch_too_large", f"operation {index}: {field} is {len(value):,} characters; "
                             f"at most {limit:,}", index=index, op=op,
                             hints=["move reference material into references/ files"])

    if action == "create":
        text("content", required=True)
    elif action == "patch":
        if "content" in op:
            if "old_string" in op or "new_string" in op or "replace_all" in op:
                raise BatchError("skill_batch_bad_field", f"operation {index}: a patch is either content (the "
                                 "whole new file) or old_string/new_string, not both", index=index, op=op)
            text("content", required=True)
        else:
            text("old_string", required=True)
            text("new_string", required=True, allow_empty=True)
            if "replace_all" in op and not isinstance(op["replace_all"], bool):
                raise BatchError("skill_batch_bad_field", f"operation {index}: replace_all is true or false",
                                 index=index, op=op)
        if "file_path" in op and clean_rel(op["file_path"], allow_skill_md=True) is None:
            raise BatchError("skill_batch_bad_path", f"operation {index}: {op['file_path']!r} is not a file "
                             "a patch may change", index=index, op=op, hints=[_path_hint("patch")])
    elif action == "delete" and "absorbed_into" in op:
        new = op["absorbed_into"]
        if not isinstance(new, str) or not new or len(new) > MAX_NAME or not new.isprintable():
            raise BatchError("skill_batch_bad_field", f"operation {index}: absorbed_into is the name of the skill "
                             f"that takes {op['name']!r}'s place, 1 to {MAX_NAME} characters", index=index, op=op)
        if new == op["name"]:
            raise BatchError("skill_batch_bad_field", f"operation {index}: a skill cannot absorb itself",
                             index=index, op=op, hints=["leave absorbed_into out to delete it with no successor"])
    elif action in ("write_file", "remove_file"):
        if clean_rel(op.get("file_path"), allow_skill_md=False) is None:
            raise BatchError("skill_batch_bad_path", f"operation {index}: {op.get('file_path')!r} is not a "
                             f"supporting-file path", index=index, op=op, hints=[_path_hint(action)])
        if action == "write_file":
            text("file_content", required=True, allow_empty=True, limit=MAX_FILE_BYTES)


# ── staging ──────────────────────────────────────────────────────────────────────────

class _Target:
    """One touched skill: where it lives, its staged copy, what vouched for its bytes."""

    def __init__(self, name: str, live: Path, *, existing: bool, skill: Any = None):
        self.name, self.live, self.existing, self.skill = name, live, existing, skill
        self.stage_root: Path | None = None
        self.staged: Path | None = None
        self.old: Path | None = None
        self.deleted = False
        self.standing: dict = {}
        self.before_fp: str | None = None
        self.before_files: dict[str, bytes] = {}
        self.touched_md_at: int | None = None
        self.renewed = False
        #: H330 — the deleted skills whose related_skills entry this batch moved here,
        #: when the skill is in the batch only for that.
        self.migrated_for: list[str] = []


def _has_link(root: Path) -> bool:
    from .signing import _is_link_like

    if _is_link_like(root):
        return True
    return any(_is_link_like(p) for p in root.rglob("*"))


def _files_of(root: Path) -> dict[str, bytes]:
    out = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            out[path.relative_to(root).as_posix()] = path.read_bytes()
    return out


def _fingerprint(root: Path) -> str:
    from .signing import source_fingerprint

    return source_fingerprint(root)


def _skills_root(create_root: Path | None) -> Path:
    if create_root is not None:
        return Path(create_root)
    from .loader import _writable_skills_dir

    return _writable_skills_dir()


def _resolve(name: str, index: int, op: dict, loader: Any, targets: dict[str, _Target],
             create_root: Path, may_see: Callable[[str], bool] | None = None) -> _Target:
    if name in targets:
        target = targets[name]
        if op["action"] == "create":       # normalize() already refused this order
            raise BatchError("skill_batch_create_not_first", f"{name!r} is created twice", index=index, op=op)
        return target
    skills = getattr(loader, "skills", {}) or {}
    if op["action"] == "create":
        live = create_root / name
        existing = skills.get(name)
        if existing is not None or live.exists():
            # review-H665 #1/#2 — the governed path previews only a skill its caller may
            # read: a hidden skill, or a folder on disk the loader did not load, answers
            # as a taken name and nothing more (a create is not a way to read it).
            if may_see is not None and (existing is None or not may_see(name)):
                raise BatchError("skill_batch_exists", f"a skill named {name!r} already exists", index=index,
                                 op=op, hints=["create the new skill under another name"])
            where = Path(existing.path) if existing is not None else live
            preview = None
            try:
                preview = file_preview(name, _SKILL_FILE, (where / _SKILL_FILE).read_text(encoding="utf-8"))
            except (OSError, UnicodeError):
                preview = None
            raise BatchError("skill_batch_exists", f"a skill named {name!r} already exists", index=index, op=op,
                             preview=preview,
                             hints=[f"to change it, patch it: {{name: {name!r}, action: 'patch', old_string, "
                                    "new_string}", "or create the new skill under another name"])
        # H349 (fourth review, m1): the registry and ``create_root/name`` are not all there
        # is. A skill of this name may be installed and not loaded (the owner's load set,
        # safe mode, a failed load), in a folder of another name or in another root: the
        # one holder check every creation path asks. Refused before any row is touched,
        # and without a word about what is there.
        from .loader import name_holder

        if name_holder(name, except_dir=live, extra_roots=[create_root], registry=skills) is not None:
            raise BatchError("skill_batch_exists", f"a skill named {name!r} already exists", index=index, op=op,
                             hints=["create the new skill under another name"])
        target = _Target(name, live, existing=False)
    else:
        skill = skills.get(name)
        if skill is None:
            raise BatchError("skill_batch_unknown_skill", f"no skill named {name!r} exists", index=index, op=op,
                             hints=["call skills_list for the names", "to make a new skill, put a create for "
                                    "it before its other operations in this batch"])
        live = Path(skill.path)
        target = _Target(name, live, existing=True, skill=skill)
        _check_standing(target, loader, index, op)
    targets[name] = target
    return target


def _check_standing(target: _Target, loader: Any, index: int, op: dict) -> None:
    from .loader import _shipped_location

    live = target.live
    if (live / "PENDING_REVIEW").exists():
        raise BatchError("skill_batch_pending_review", f"{target.name!r} awaits the owner's review "
                         "(quarantine): it cannot be edited until it is approved or discarded",
                         index=index, op=op)
    standing_of = getattr(loader, "owner_standing", None)
    try:
        standing = standing_of(target.skill) if callable(standing_of) else {}
    except Exception:
        logger.warning("skill batch: the standing of %s could not be read", target.name, exc_info=True)
        standing = {"unreadable": True}
    if standing.get("bundled") or not getattr(target.skill, "external", True) or _shipped_location(live):
        raise BatchError("skill_batch_bundled", f"{target.name!r} ships with Nerva and cannot be changed here",
                         index=index, op=op,
                         hints=["create a new skill that extends it instead"])
    if standing.get("unreadable"):
        raise BatchError("skill_batch_unreadable", f"{target.name!r} could not be read just now; nothing was "
                         "changed", index=index, op=op, hints=["try again"])
    if standing.get("key_missing"):
        raise BatchError("skill_batch_signing_key_missing", f"{target.name!r} is signed with a key this hub does "
                         "not have now, so its signature could not be renewed", index=index, op=op)
    target.standing = {k: standing.get(k) for k in ("signed", "approved")}


def edit_refusal(name: str, loader: Any) -> dict | None:
    """H147 — why a batch would refuse to change the installed skill ``name`` now, before
    any operation is looked at (``{"reason", "detail"}``), or None when it would not. The
    Skills page reads it to say up front that a skill cannot be edited; :func:`run_batch`
    checks it all again. A link is named first: with one, nothing else can be read."""
    from .validate import folder_safe

    skill = (getattr(loader, "skills", {}) or {}).get(name)
    if skill is None:
        return {"reason": "skill_batch_unknown_skill", "detail": f"no skill named {name!r} exists"}
    target, op = _Target(name, Path(skill.path), existing=True, skill=skill), {"name": name}
    try:
        if _has_link(target.live):
            raise BatchError("skill_batch_linked", f"{name!r} contains a link; linked skills are not edited here")
        _check_standing(target, loader, 0, op)
        if len(name) > MAX_NAME:
            raise BatchError("skill_batch_bad_name", f"{name!r} is longer than {MAX_NAME} characters, so it is not "
                             "edited here")
        if not folder_safe(name):
            # The check every write ends with refuses this name, and a batch does not rename.
            raise BatchError("skill_batch_invalid_skill_md", f"{name!r} cannot name a skill folder (letters, digits, "
                             "spaces, '.', '_' or '-', starting with a letter or digit), so its files are not "
                             "edited here until its name changes: change `name:` in its SKILL.md on the hub's "
                             "computer, then restart the hub")
    except BatchError as exc:
        return {"reason": exc.reason, "detail": str(exc)}
    except OSError:
        return {"reason": "skill_batch_unreadable", "detail": f"{name!r} could not be read just now"}
    return None


def _usage_name(target: _Target) -> str:
    """The key of ``target``'s row in the usage sidecar: the skill's registered name."""
    return getattr(target.skill, "name", None) or target.name


def _pinned_error(names: list[str], *, owner: bool, index: int | None = None, op: dict | None = None) -> BatchError:
    """H349 — the refusal of a delete a pin stops. An agent's batch is told to ask the
    owner; a caller acting for the owner (the journey's forget) is told to unpin."""
    listed = ", ".join(repr(n) for n in names)
    is_are = "is" if len(names) == 1 else "are"
    if owner:
        return BatchError("skill_batch_pinned", f"{listed} {is_are} pinned: unpin it first (nerva skills unpin, "
                          "or the Skill Switches panel)", index=index, op=op, hints=["unpin it, then delete it"])
    return BatchError("skill_batch_pinned", f"{listed} {is_are} pinned by the owner, so a batch does not delete "
                      "it; a patch still goes through", index=index, op=op,
                      hints=["patch it instead, or ask the owner to unpin it (nerva skills unpin, or the Skill "
                             "Switches panel)"])


def _refuse_pinned(target: _Target, loader: Any, index: int, op: dict, *, owner: bool) -> None:
    """H349 — the early check of a delete against the owner's pin, so a dry run and a
    proposal are refused before anything is staged (Hermes: the pin guards tool-driven
    deletion; patches still go through). It is checked again under the sidecar's lock
    immediately before the swap (:func:`run_batch`), which is the check that counts."""
    blocks = getattr(getattr(loader, "_usage", None), "pin_blocks", None)
    if callable(blocks) and blocks(_usage_name(target)):
        raise _pinned_error([target.name], owner=owner, index=index, op=op)


def _stage(target: _Target, batch_id: str) -> None:
    parent = target.live.parent
    target.stage_root = parent / f".skill-batch-{batch_id}"
    (target.stage_root / "new").mkdir(parents=True, exist_ok=True)
    (target.stage_root / "old").mkdir(parents=True, exist_ok=True)
    target.staged = target.stage_root / "new" / target.live.name
    if target.existing:
        if _has_link(target.live):
            raise BatchError("skill_batch_linked", f"{target.name!r} contains a link; a batch does not edit "
                             "linked skills")
        target.before_fp = _fingerprint(target.live)
        target.before_files = _files_of(target.live)
        shutil.copytree(target.live, target.staged, symlinks=True)
    else:
        target.staged.mkdir()


def _read_text(target: _Target, rel: str, index: int, op: dict) -> str:
    path = target.staged / rel
    if not path.is_file():
        files = sorted(p.relative_to(target.staged).as_posix() for p in target.staged.rglob("*") if p.is_file())
        raise BatchError("skill_batch_file_missing", f"{target.name!r} has no file {rel!r}", index=index, op=op,
                         hints=["its files: " + (", ".join(files[:30]) or "none"),
                                "write_file creates a supporting file"])
    data = path.read_bytes()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise BatchError("skill_batch_binary", f"{rel!r} of {target.name!r} is not text, so it cannot be "
                         "patched", index=index, op=op, hints=["replace it whole with write_file"]) from None
    return text.replace("\r\n", "\n")


def _write(target: _Target, rel: str, text: str) -> None:
    path = target.staged / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _apply_op(target: _Target, index: int, op: dict) -> None:
    action = op["action"]
    if action == "create":
        _write(target, _SKILL_FILE, op["content"])
        target.touched_md_at = index
    elif action == "delete":
        target.deleted = True
    elif action == "write_file":
        rel = clean_rel(op["file_path"], allow_skill_md=False)
        if (target.staged / rel).is_dir():
            raise BatchError("skill_batch_bad_path", f"{rel!r} is a folder in {target.name!r}", index=index, op=op,
                             hints=[_path_hint(action)])
        if len(op["file_content"].encode("utf-8")) > MAX_FILE_BYTES:
            raise BatchError("skill_batch_too_large", f"file_content is over {MAX_FILE_BYTES:,} bytes",
                             index=index, op=op)
        _write(target, rel, op["file_content"])
    elif action == "remove_file":
        rel = clean_rel(op["file_path"], allow_skill_md=False)
        if not (target.staged / rel).is_file():
            files = sorted(p.relative_to(target.staged).as_posix() for p in target.staged.rglob("*") if p.is_file())
            raise BatchError("skill_batch_file_missing", f"{target.name!r} has no file {rel!r}", index=index,
                             op=op, hints=["its files: " + (", ".join(files[:30]) or "none")])
        (target.staged / rel).unlink()
        parent = (target.staged / rel).parent
        while parent != target.staged and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
    elif action == "patch":
        rel = clean_rel(op.get("file_path", _SKILL_FILE), allow_skill_md=True)
        current = _read_text(target, rel, index, op)
        if "content" in op:
            new = op["content"]
        else:
            old, replacement = op["old_string"].replace("\r\n", "\n"), op["new_string"].replace("\r\n", "\n")
            count = current.count(old)
            if count == 0:
                close = _closest_line(current, old)
                hints = ["old_string must match the file exactly, spaces and line breaks included",
                         "read the file with skill_view first; file_preview below is the file as this batch "
                         "has it at this operation"]
                if close is not None:
                    hints.append(f"the closest line is {close[0]}: {close[1].strip()[:200]!r}")
                raise BatchError("skill_batch_patch_no_match", f"old_string is not in {rel!r} of {target.name!r}",
                                 index=index, op=op, hints=hints,
                                 preview=file_preview(target.name, rel, current,
                                                      around=close[0] if close else None))
            if count > 1 and not op.get("replace_all"):
                first = current[:current.index(old)].count("\n") + 1
                raise BatchError("skill_batch_patch_ambiguous", f"old_string occurs {count} times in {rel!r} of "
                                 f"{target.name!r}", index=index, op=op,
                                 hints=["add surrounding lines to old_string so it matches once",
                                        "or set replace_all: true to change every occurrence"],
                                 preview=file_preview(target.name, rel, current, around=first))
            new = current.replace(old, replacement) if op.get("replace_all") else current.replace(old, replacement, 1)
        _write(target, rel, new)
        if rel == _SKILL_FILE:
            target.touched_md_at = index


def _final_check(target: _Target, loader: Any, ops: list[dict], last_index: dict[str, int]) -> None:
    """Every SKILL.md the batch leaves must pass H350 and keep its skill's name."""
    from .validate import validate_skill_md

    if target.deleted:
        return
    index = target.touched_md_at if target.touched_md_at is not None else last_index.get(target.name)
    # A skill in the batch only for a migrated reference has no operation of its own.
    op = ops[index] if index is not None else {"name": target.name, "action": "patch", "file_path": _SKILL_FILE}
    md = target.staged / _SKILL_FILE
    try:
        text = md.read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        raise BatchError("skill_batch_invalid_skill_md", f"{target.name!r} would be left without a readable "
                         "SKILL.md", index=index, op=op) from None
    if len(text) > MAX_SKILL_MD_CHARS:
        raise BatchError("skill_batch_too_large", f"{target.name!r}'s SKILL.md would be {len(text):,} characters; "
                         f"at most {MAX_SKILL_MD_CHARS:,}", index=index, op=op,
                         hints=["move reference material into references/ files"])
    problems = validate_skill_md(text)
    if problems:
        line = next((p.line for p in problems if p.line is not None), None)
        raise BatchError("skill_batch_invalid_skill_md", f"{target.name!r}'s SKILL.md would not be valid: "
                         + "; ".join(str(p) for p in problems), index=index, op=op,
                         hints=["a SKILL.md opens with frontmatter: ---, name: <name>, description: Use when "
                                "<trigger>. <what it does>., ---, then the body"],
                         preview=file_preview(target.name, _SKILL_FILE, text, around=line),
                         extra={"problems": [p.as_dict() for p in problems]})
    naming = getattr(loader, "manifest_name", None)
    try:
        declared = naming(target.staged, text) if callable(naming) else target.name
    except Exception:
        declared = None
    if declared != target.name:
        raise BatchError("skill_batch_rename", f"{target.name!r}'s SKILL.md would name it {declared!r}: a batch "
                         "keeps each skill's name", index=index, op=op,
                         hints=[f"set name: {target.name} in the frontmatter",
                                "to rename, create the new skill and delete the old one in a separate call"],
                         preview=file_preview(target.name, _SKILL_FILE, text))


def _diffs(target: _Target) -> list[dict]:
    after = {} if target.deleted else _files_of(target.staged)
    out = []
    for rel in sorted(set(target.before_files) | set(after)):
        old, new = target.before_files.get(rel), after.get(rel)
        if old == new:
            continue
        a, b = _text_of(old), _text_of(new)
        unreadable = new is not None and b is None
        if a is not None and b is not None:
            text = "".join(difflib.unified_diff(a.splitlines(keepends=True), b.splitlines(keepends=True),
                                                fromfile=f"{rel} (now)", tofile=f"{rel} (after)"))
        elif b is not None and new is not None:
            # review-H665 r4: text replacing a binary file is shown whole, every line added, so
            # the owner never approves text the diff hid behind "(binary)".
            text = f"{rel}: binary file replaced by text\n" + "".join(
                "+" + line + ("" if line.endswith(("\n", "\r")) else "\n") for line in b.splitlines(keepends=True))
        else:
            text = "(binary)"
        change = "added" if old is None else "removed" if new is None else "changed"
        entry = {"file": rel, "change": change, "diff": text[:MAX_DIFF_CHARS]}
        if unreadable:
            # Bytes no owner can read as text: the governed path refuses this one.
            entry["added_unreadable"] = True
        if len(text) > MAX_DIFF_CHARS:
            entry["diff_truncated"] = True
            if _adds_past(text, MAX_DIFF_CHARS):
                # Text the change adds would go unseen: the governed path refuses this one.
                entry["added_truncated"] = True
        out.append(entry)
    return out


def _text_of(data: bytes | None) -> str | None:
    """A file's bytes as text; "" for no file, None when they are not UTF-8."""
    try:
        return (data or b"").decode("utf-8")
    except UnicodeDecodeError:
        return None


def _adds_past(text: str, cut: int) -> bool:
    """Whether any added line of a diff reaches past ``cut``. A removed or unchanged line
    extends no skill's standing over text nobody saw, so only an added line counts."""
    start = text.rfind("\n", 0, cut) + 1          # the line the cut falls in, whole
    # The "+++" file header opens the diff, long before any cut: every "+" line here is added.
    return any(line.startswith("+") for line in text[start:].splitlines())


def _lint(target: _Target) -> list[dict]:
    if target.deleted:
        return []
    from .validate import lint_skill_md

    try:
        return [p.as_dict() for p in lint_skill_md((target.staged / _SKILL_FILE).read_bytes(),
                                                   folder=target.live.name)]
    except Exception:
        return []


def _cleanup(targets: list[_Target]) -> None:
    for root in {t.stage_root for t in targets if t.stage_root is not None}:
        shutil.rmtree(root, ignore_errors=True)


# ── the swap ─────────────────────────────────────────────────────────────────────────

def _swap(target: _Target) -> None:
    target.old = target.stage_root / "old" / target.live.name
    if target.existing:
        _rename(target.live, target.old)
        if target.deleted:
            return
        try:
            _rename(target.staged, target.live)
        except BaseException:
            _rename(target.old, target.live)      # this skill is whole again before the undo
            target.old = None
            raise
    else:
        if target.live.exists():
            raise FileExistsError(str(target.live))
        _rename(target.staged, target.live)


def _unswap(target: _Target, loader: Any) -> None:
    if target.existing:
        if not target.deleted and target.live.exists():
            os.rename(target.live, target.stage_root / "new" / f"{target.live.name}.undone")
        os.rename(target.old, target.live)
        if target.renewed and target.standing.get("approved"):
            try:
                from .signing import source_snapshot

                loader.restore_standing(target.live, {"approved": True}, snapshot=source_snapshot(target.live))
            except Exception:
                logger.warning("skill batch: the approval of %s could not be put back", target.name, exc_info=True)
    else:
        os.rename(target.live, target.stage_root / "new" / f"{target.live.name}.undone")


def _renew(target: _Target, loader: Any, staged_fp: str) -> None:
    """Give the new bytes the standing the old ones had: the owner wrote or approved them."""
    if not target.existing or target.deleted or not (target.standing.get("signed") or target.standing.get("approved")):
        return
    from .signing import source_snapshot

    after = source_snapshot(target.live)
    if after.fingerprint != staged_fp:
        raise RuntimeError("changed during the swap")
    target.renewed = True
    loader.restore_standing(target.live, target.standing, snapshot=after)


def _reload(loader: Any, targets: list[_Target]) -> None:
    skills = getattr(loader, "skills", None)
    for target in targets:
        if target.deleted:
            if isinstance(skills, dict):
                for key, skill in list(skills.items()):
                    if Path(skill.path) == target.live:
                        del skills[key]
            store = getattr(loader, "_approval_store", None)
            try:
                if store is not None:
                    store.prune_missing()
            except Exception:
                logger.debug("skill batch: approval prune skipped", exc_info=True)
            continue
        try:
            loader._load_skill(target.live, discovery_root=target.live.parent)
        except Exception:
            logger.warning("skill batch: %s could not be reloaded", target.name, exc_info=True)


def _note_patched(loader: Any, targets: list[_Target]) -> None:
    """H354 — count one ``patch`` for each skill an applied batch changed in place.

    A created skill is not a patch of anything, and a deleted one is gone; the skills the
    batch edited (patch, write_file, remove_file) are the ones the owner's direct edit
    path used to leave uncounted. Only a batch that landed reaches this (a dry run, a
    refusal and a rolled-back swap all return first); best-effort like the loader's hook."""
    note = getattr(loader, "note_usage", None)
    if not callable(note):
        return
    for target in targets:
        if target.existing and not target.deleted:
            try:
                # The sidecar is keyed by the skill's own name, as the `use` hook writes it.
                note(getattr(target.skill, "name", None) or target.name, "patch")
            except Exception:
                logger.debug("skill batch: usage note skipped for %s", target.name, exc_info=True)


def _settle_created(loader: Any, targets: list[_Target], actor: str) -> list[dict]:
    """H046 / H349 — write the sidecar row of every skill this batch creates, now, before
    its folder appears; hand back what was there (one snapshot per skill), for
    :func:`_unsettle`.

    The row is decided at creation and by the bytes (``SkillUsageStore.settle_created``):
    fresh, never pinned, with the counters of the row that was there only when the staged
    bytes are the ones that row last saw. A ``create`` in a batch the model proposed
    (applied on the owner's card, ``actor`` the batch's origin) carries the sticky agent
    marker, as ``generate_skill`` sets it, so the learning journey lists it from the start;
    its write origin is the model's skill tool inside a turn (Hermes: a foreground
    ``skill_manage create`` is user-directed), so the curator never ages it out. A skill
    the owner's own batch created is not agent-made.

    Written before the swap so that no later registration has to remember anything: a
    skill the owner's load set keeps unloaded, or a crash right after the swap, finds the
    right row at whatever start first sees the folder. Raises when the sidecar cannot be
    written — the batch then creates nothing, rather than a skill that reads as nobody's
    or inherits what an earlier holder of the name left (a pin)."""
    usage = getattr(loader, "_usage", None)
    settle = getattr(usage, "settle_created", None)
    if not callable(settle):
        return []
    from .usage import WRITE_TOOL

    agent = str(actor or "").startswith("agent")
    fingerprint = getattr(loader, "folder_fingerprint", None)
    name_of = getattr(loader, "manifest_name", None)
    prior: list[dict] = []
    try:
        for target in targets:
            if target.existing or target.deleted or target.staged is None:
                continue
            # The sidecar is keyed by the name the skill will register under.
            name = target.name
            if callable(name_of):
                try:
                    name = name_of(target.live, (target.staged / _SKILL_FILE).read_text(encoding="utf-8")) or name
                except (OSError, UnicodeError):
                    name = target.name
            staged_fp = fingerprint(target.staged) if callable(fingerprint) else ""
            prior.append(settle(name, staged_fp, agent_created=agent, write_origin=WRITE_TOOL if agent else ""))
    except BaseException:
        _unsettle(loader, prior)
        raise
    return prior


def _unsettle(loader: Any, prior: list[dict]) -> None:
    """Put the sidecar rows back as they were: the creation did not happen."""
    put_back = getattr(getattr(loader, "_usage", None), "put_back", None)
    if not callable(put_back):
        return
    for snapshot in reversed(prior or []):
        try:
            put_back(snapshot)
        except Exception:
            logger.warning("skill batch: a usage row could not be put back", exc_info=True)


# ── H330: a delete, what absorbs it, and what still names it ────────────────────────

#: Why a skill that names a deleted one was not rewritten, from the refusal an edit of it gets.
_NOT_EDITABLE = {
    "skill_batch_pending_review": "awaits the owner's review (quarantine)",
    "skill_batch_bundled": "ships with Nerva",
    "skill_batch_unreadable": "could not be read just now",
    "skill_batch_signing_key_missing": "is signed with a key this hub does not have",
    "skill_batch_linked": "contains a link",
}


# ── H332: the package check of what the batch leaves ────────────────────────────────

def _package_of(root: Path, changed: dict[str, bytes] | None = None) -> tuple[list, list[str]]:
    from . import package_scan

    return package_scan.tree_with(root, changed or {})


def _refused_by_scan(target: _Target, refused: Any, ops: list[dict]) -> BatchError:
    """What the caller learns when the package check stops the batch: the finding, the
    operation that wrote the file it is in (when one did), and what to do."""
    if refused.reason != "scan_dangerous":
        return BatchError("skill_batch_scan_unavailable", f"{target.name!r} could not be put through the package "
                          "check, so nothing was applied", hints=["try again; nothing changed"])
    from .package_scan import refusal_text

    report = refused.as_dict()
    where = next((f["path"] for f in report["findings"] if f["severity"] == "critical"), "")
    index = next((i for i, op in reversed(list(enumerate(ops)))
                  if op["name"] == target.name and op.get("file_path", _SKILL_FILE) == where), None)
    return BatchError("skill_batch_scan_dangerous", f"the package check refuses {target.name!r}: "
                      f"{refusal_text(report)}. Nothing was applied, and no approval overrides this",
                      index=index, op=ops[index] if index is not None else {"name": target.name},
                      hints=["leave that line out (for an installer, link to its page instead) and send the batch "
                             "again"], extra={"scan": report})


def _score(order: list[_Target], ops: list[dict], actor: str, *, dry_run: bool, admitted: list,
           write_gate: Callable[[dict], str] | None) -> dict[str, dict]:
    """The package check of every folder the batch would leave, whole, by skill. A dangerous
    one raises :class:`BatchError`, dry run or not: the refusal is recorded and crosses the
    ``skill.generation`` gate as a denial. A dry run records nothing else; an apply adds one
    :class:`package_scan.Admission` per skill to ``admitted``, for the caller to settle."""
    from agents.core.acquisition.promotion import cross_skill_gate, hub_skill_kernel_gate

    from . import package_scan

    gate = write_gate or hub_skill_kernel_gate("skill.generation", title="Write skills in a batch")
    reports: dict[str, dict] = {}
    for target in order:
        if target.deleted:
            continue

        def ask(scanned: dict, name: str = target.name) -> str:
            if scanned["decision"] != package_scan.BLOCK:
                return ""                      # the batch crosses once, with every verdict (_cross_kernel)
            return cross_skill_gate(gate, {"kind": "skill.generation", "action": "write", "operation": "batch",
                                           "agent": actor, "name": name, "requested_by": actor, "risk_tier": 3,
                                           "reversible": True, "approval_mode": "owner", **scanned})

        try:
            files, odd = _package_of(target.staged)
            if dry_run:
                report = package_scan.review(files, odd=odd)
                if report["decision"] != package_scan.BLOCK:
                    reports[target.name] = report
                    continue
            admission = package_scan.admit(files, odd=odd, name=target.name, source=f"batch:{actor}",
                                           trust=package_scan.OWNER_REVIEWED, gate=ask)
        except package_scan.PackageRefused as exc:
            raise _refused_by_scan(target, exc, ops) from exc
        except Exception as exc:
            logger.warning("skill batch: %s could not be scored", target.name, exc_info=True)
            raise _refused_by_scan(target, package_scan.PackageRefused("scan_unavailable"), ops) from exc
        admitted.append((target, admission))
        reports[target.name] = admission.as_dict()
    return reports


def scan_note(skills: list[dict]) -> str:
    """The skills of a batch the package check has something serious to say about, for a
    card's one-line summary (what Telegram and the command line show)."""
    from .package_scan import noted

    return "; ".join(f"{s.get('name')}: {said}" for s in skills if (said := noted(s.get("scan"))))


def _generation_allowed(index: int, op: dict, actor: str) -> None:
    """A create crosses the ``skill.generation`` contract ``generate_skill`` crosses."""
    from .loader import _skill_generation_allowed

    if not _skill_generation_allowed({"action": "generate", "agent": actor or "owner", "name": op["name"]}):
        raise BatchError("skill_batch_generation_refused", f"operation {index}: the skill-generation contract "
                         f"refused a new skill named {op['name']!r}", index=index, op=op)


def _absorbers(ops: list[dict], targets: dict[str, _Target], loader: Any,
               may_see: Callable[[str], bool] | None) -> dict[str, str | None]:
    """``{deleted skill: absorbing skill or None}``. The absorbing skill must be one the
    batch creates or a loaded skill the caller may see, and not one awaiting review."""
    skills = getattr(loader, "skills", {}) or {}
    created = {t.name for t in targets.values() if not t.existing}
    out: dict[str, str | None] = {}
    for index, op in enumerate(ops):
        if op["action"] != "delete":
            continue
        new = op.get("absorbed_into")
        out[op["name"]] = new
        if not new or new in created:
            continue
        skill = skills.get(new)
        if skill is None or (may_see is not None and not may_see(new)):
            raise BatchError("skill_batch_absorbed_unknown", f"operation {index}: no skill named {new!r} exists to "
                             f"absorb {op['name']!r}", index=index, op=op,
                             hints=["call skills_list for the names", "or create the absorbing skill in this batch"])
        if (Path(skill.path) / "PENDING_REVIEW").exists():
            raise BatchError("skill_batch_absorbed_pending_review", f"operation {index}: {new!r} awaits the owner's "
                             "review (quarantine), so it cannot take another skill's place yet", index=index, op=op,
                             hints=["ask the owner to approve it first, or name another skill"])
    return out


def _read_md(folder: Path | None) -> str | None:
    try:
        return (Path(folder) / _SKILL_FILE).read_bytes().decode("utf-8")
    except (OSError, UnicodeError, TypeError):
        return None


def _referrers(targets: dict[str, _Target], loader: Any) -> list[tuple[str, Path, _Target | None]]:
    """Every skill the batch leaves standing, with the folder that holds its bytes after
    the batch (the staging copy for a skill the batch touches)."""
    skills = getattr(loader, "skills", {}) or {}
    pool = [(name, t.staged, t) for name, t in targets.items() if not t.deleted]
    pool += [(name, Path(s.path), None) for name, s in sorted(skills.items()) if name not in targets]
    return pool


def _migrate_related(deletes: dict[str, str | None], targets: dict[str, _Target], loader: Any, batch_id: str, *,
                     may_see: Callable[[str], bool] | None, expect: dict | None, blocked: dict[str, str]) -> None:
    """Move each ``related_skills`` entry that names a deleted skill to its absorbing
    skill, on the referring skill's staging copy: the skill joins the batch, so its diff
    is shown and the swap (and its rollback) covers it. A skill the batch may not edit is
    left for the report, with why in ``blocked``."""
    from . import references
    from .validate import validate_skill_md

    moves: dict[str, set[str]] = {}
    for name, new in deletes.items():
        if new:
            moves.setdefault(new, set()).update(references.identities(targets[name].skill))
    if not moves:
        return
    old = set().union(*moves.values())
    skills = getattr(loader, "skills", {}) or {}
    for name, folder, target in _referrers(targets, loader):
        text = _read_md(folder)
        named = set(references.related_names(text)) & old if text is not None else set()
        if not named:
            continue
        new_text = text
        for new, names in moves.items():
            # The absorbing skill's own related_skills drops the entry: a skill is never its own relation.
            new_text = references.rewrite_related(new_text, names, None if new == name else new) or new_text
        if target is None:
            if may_see is not None and not may_see(name):
                continue                       # counted in the report, never named
            if expect is not None and name not in expect:
                blocked[name] = "not in the batch the owner approved"
                continue
        if new_text == text:
            blocked[name] = "its related_skills could not be rewritten exactly"
            continue
        if target is None:
            if validate_skill_md(new_text):
                blocked[name] = "its SKILL.md does not pass the check"
                continue
            candidate = _Target(name, Path(folder), existing=True, skill=skills[name])
            try:
                _check_standing(candidate, loader, None, {"name": name, "action": "patch"})
                if _has_link(candidate.live):
                    raise BatchError("skill_batch_linked", f"{name!r} contains a link")
                if not _passes_scan(candidate.live, new_text):
                    raise BatchError("skill_batch_scan_dangerous", "the package check refuses it")
            except BatchError as exc:
                blocked[name] = _NOT_EDITABLE.get(exc.reason, exc.detail)
                continue
            targets[name] = candidate
            _stage(candidate, batch_id)
            if expect is not None and expect.get(name) != candidate.before_fp:
                raise BatchError("skill_batch_drifted", f"{name!r} changed after this batch was checked; nothing "
                                 "was applied", hints=["propose the batch again against the skill as it is now"])
            if _read_md(candidate.staged) != text:
                raise BatchError("skill_batch_drifted", f"{name!r} changed while the batch was staged; nothing was "
                                 "applied", hints=["try again"])
            target = candidate
        _write(target, _SKILL_FILE, new_text)
        target.migrated_for = sorted(d for d, new in deletes.items()
                                     if new and references.identities(targets[d].skill) & named)


def _passes_scan(folder: Path, skill_md: str) -> bool:
    """H332 — whether ``folder`` with this SKILL.md would pass the package check. One that
    would not is left as it is, so it does not stop the delete of another skill."""
    from . import package_scan

    files, odd = _package_of(folder, {_SKILL_FILE: skill_md.encode("utf-8")})
    return package_scan.review(files, odd=odd)["decision"] != package_scan.BLOCK


def _shown_members(members: list[str], may_see: Callable[[str], bool] | None, named: set[str],
                   loader: Any) -> tuple[list[str], int]:
    """``(members the caller may see, how many it may not)``. A bundle can list a skill the
    caller may not see; on the governed path that member is counted, never named, as every
    other skill the agent may not see is. A member is judged by the skill it names as the
    bundle resolves it (:func:`bundles.find_member`: a path, or a name in any case), so a
    member naming a skill the batch deletes or absorbs into is shown, however it is
    written, as the one the apply rewrites (review-H330 r2). A member that names no loaded
    skill is shown only when it is a name the batch itself gives (a skill it creates)."""
    if may_see is None:
        return list(members), 0
    from . import bundles

    skills = getattr(loader, "skills", {}) or {}
    pool = list(skills.values())
    key_of = {id(skill): key for key, skill in skills.items()}
    shown = []
    for member in members:
        skill, _why = bundles.find_member(pool, member)
        key = key_of.get(id(skill)) if skill is not None else None
        if (member in named) if key is None else (key in named or may_see(key)):
            shown.append(member)
    return shown, len(members) - len(shown)


def _report(deletes: dict[str, str | None], targets: dict[str, _Target], loader: Any, holders: Any, *,
            may_see: Callable[[str], bool] | None, blocked: dict[str, str], bundle_moves: list[dict],
            bundle_left: list[dict], exclude_batch: str | None, job_moves: list[dict] | None = None) -> list[dict]:
    """For each deleted skill: what the batch migrates to its absorbing skill, and every
    reference it leaves where it is (``left``) — other skills' related_skills and text,
    bundles, scheduled jobs, the load set, the switches, pending proposals and batches.
    A skill the caller may not see is counted (``hidden``), never named."""
    from . import references

    others = [references.read_skill(name, folder) for name, folder in
              [(name, folder) for name, folder, _t in _referrers(targets, loader)]
              + references.not_loaded(loader, [t.live for t in targets.values()])]
    stored = holders.texts()
    if may_see is not None:
        # An agent proposing a batch learns that a webhook or a room names the skill, not which:
        # the owner chose those names and the agent may not otherwise see them.
        texts, unread = stored
        stored = ([{"holder": row["holder"], "text": row["text"]} for row in texts],
                  [{"holder": row["holder"], "unreadable": True} for row in unread])
    named = set(deletes) | {new for new in deletes.values() if new}
    out = []
    for name, new in deletes.items():
        skill = targets[name].skill
        ids = references.identities(skill)
        # The absorbing skill's own entry is dropped, not moved (a skill is never its own relation).
        migrated: list[dict] = [{"holder": "skill", "name": t.name, "field": "related_skills",
                                 **({"dropped": True} if t.name == new else {})}
                                for t in targets.values() if name in t.migrated_for]
        for move in bundle_moves:
            if name in move["skills"]:
                before, hidden_members = _shown_members(move["before"], may_see, named, loader)
                after, _n = _shown_members(move["after"], may_see, named, loader)
                migrated.append({"holder": "bundle", "name": move["name"], "slug": move["slug"], "before": before,
                                 "after": after, **({"hidden_members": hidden_members} if hidden_members else {})})
        moved_jobs = [m for m in job_moves or [] if name in m["skills"]]
        migrated += [{"holder": "job", "id": m["id"], "name": m["name"], "changes": m["changes"]} for m in moved_jobs]
        left: list[dict] = []
        hidden = 0
        for other in others:
            related, mentions = ids & set(other.related()), other.mentions(ids)
            unread = other.not_checked()
            if not related and not mentions and not unread:
                continue
            if may_see is not None and not may_see(other.name):
                hidden += bool(related or mentions)
                continue
            if related:
                left.append({"holder": "skill", "name": other.name, "field": "related_skills",
                             "why": blocked.get(other.name) or ("no absorbing skill named" if not new
                                                                else "not rewritten")})
            for rel, lines in mentions:
                left.append({"holder": "skill", "name": other.name, "field": "text", "file": rel,
                             "lines": lines[:references.MAX_LINES]})
            left += unread
        # On the governed path a skipped bundle file is reported without its file name, which
        # the owner chose and the agent may not otherwise see.
        left += [{k: v for k, v in entry.items() if not (may_see is not None and k == "file")}
                 for entry in bundle_left if entry["skill"] == name]
        left += references.outside(name, skill, new, holders, exclude_batch=exclude_batch,
                                   moved_jobs={m["id"] for m in moved_jobs}, stored=stored)
        entry = {"skill": name, "absorbed_into": new, "migrated": migrated, "left": left[:references.MAX_LEFT]}
        if len(left) > references.MAX_LEFT:
            entry["more"] = len(left) - references.MAX_LEFT
        if hidden:
            entry["hidden"] = hidden
        out.append(entry)
    return out


def blocking(entry: dict) -> list[dict]:
    """What keeps the skill of one ``references`` entry from being retired by a consolidation:
    everything still naming it but the absorbing skill's own text, which says what it
    replaced and which the owner reads whole on the card."""
    return [row for row in entry.get("left") or []
            if not (row.get("holder") == "skill" and row.get("name") == entry.get("absorbed_into")
                    and row.get("field") == "text")]


def _still_referenced(entries: list[dict]) -> BatchError | None:
    held = {entry["skill"]: blocking(entry) for entry in entries}
    held = {name: rows for name, rows in held.items() if rows}
    if not held:
        return None
    said = "; ".join(f"{name}: " + ", ".join(sorted({_reference_words(row) for row in rows})[:5])
                     for name, rows in sorted(held.items()))
    return BatchError("skill_batch_still_referenced", f"something still names a skill this batch would retire "
                      f"({said}), so nothing was changed and every skill stays active",
                      hints=["change what names it, or ask for a new consolidation: it moves what it can and keeps "
                             "the rest active"], extra={"held": held})


def _reference_words(row: dict) -> str:
    named = row.get("name") or row.get("id") or row.get("setting") or row.get("file") or ""
    return f"{row.get('holder')} {named}".strip() + (" (could not be read)" if row.get("unreadable") else "")


def still_named(gone: dict[str, tuple[Any, str | None]], loader: Any, holders: Any, *,
                exclude_batch: str | None = None, seen: dict[Path, Any] | None = None) -> list[dict]:
    """Every reference to the skills ``gone`` (name to ``(skill, absorbing skill)``) as the
    live folders, bundles and holders are now: ``[{skill, absorbed_into, left}]``. ``seen``
    keeps the folders read, for a caller that asks about several skills at one moment."""
    from . import references

    seen = {} if seen is None else seen

    def read(name: str, folder: Path) -> Any:
        if folder not in seen:
            seen[folder] = references.read_skill(name, folder)
        return seen[folder]

    others = [read(name, folder) for name, folder in
              [(name, Path(skill.path)) for name, skill in sorted((getattr(loader, "skills", {}) or {}).items())
               if name not in gone]
              + references.not_loaded(loader, [Path(skill.path) for skill, _new in gone.values()])]
    stored = holders.texts()
    try:
        moves, bundle_left = references.bundle_plan(gone, [skill for skill, _new in gone.values()], holders)
        bundle_left += [{"holder": "bundle", "skill": name, "name": move["name"], "slug": move["slug"]}
                        for move in moves for name in move["skills"]]
    except Exception:
        logger.warning("skill references: the bundles could not be read", exc_info=True)
        bundle_left = [{"holder": "bundle", "skill": name, "unreadable": True} for name in gone]
    out = []
    for name, (skill, new) in gone.items():
        ids = references.identities(skill)
        left = []
        for other in others:
            related = ids & set(other.related())
            if related:
                left.append({"holder": "skill", "name": other.name, "field": "related_skills"})
            left += [{"holder": "skill", "name": other.name, "field": "text", "file": rel,
                      "lines": lines[:references.MAX_LINES]}
                     for rel, lines in other.mentions(ids) if not (related and rel == _SKILL_FILE)]
            left += other.not_checked()
        left += [entry for entry in bundle_left if entry["skill"] == name]
        left += references.outside(name, skill, new, holders, exclude_batch=exclude_batch, stored=stored)
        out.append({"skill": name, "absorbed_into": new, "left": left})
    return out


def _load_absorbers(loader: Any, created: list[_Target], names: set[str]) -> None:
    """Load what the batch created and check that each absorbing skill is one the hub offers:
    a skill it does not load or does not show cannot take another's place."""
    for target in created:
        loader._load_skill(target.live, discovery_root=target.live.parent)
    for name in sorted(names):
        skill = (getattr(loader, "skills", {}) or {}).get(name)
        why = "it does not load" if skill is None else loader.catalog_gate(skill)
        if why:
            raise BatchError("skill_batch_absorber_unusable", f"{name!r} cannot take another skill's place on this hub "
                             f"({why}), so nothing was changed and every skill stays active",
                             hints=["the load set, the skill switches and the signing rules decide what is offered"])


def _job_drift(moves: list[dict], allowed: dict[str, str], holders: Any) -> str | None:
    """The first job the owner approved a change of that is no longer as they saw it. One that
    was deleted since needs no change."""
    planned = {move["id"]: move["pin"] for move in moves}
    try:
        there = {str(getattr(job, "id", "")): str(getattr(job, "name", "")) for job in holders.jobs()}
    except Exception:
        return "?"
    return next((there[job_id] or job_id for job_id, pin in sorted(allowed.items())
                 if job_id in there and planned.get(job_id) != pin), None)


def _rewrite_jobs(moves: list[dict], holders: Any, written: list[dict]) -> None:
    """Save each planned job text through the owner's edit path; ``written`` collects what was
    changed so a failure can put every one back."""
    from . import references

    for move in moves:
        now = next((job for job in holders.jobs() if str(job.id) == move["id"]), None)
        if now is None:
            continue
        if references.job_pin(now.action) != move["pin"]:
            raise BatchError("skill_batch_drifted", f"the job {move['name']!r} changed while the batch was applied; "
                             "nothing was applied", hints=["try again"])
        written.append(move)
        holders.edit_job(move["id"], move["action"])


def _restore_jobs(written: list[dict], holders: Any) -> list[str]:
    """Put back each rewritten job's action; the jobs that could not be are returned."""
    from . import references

    stuck = []
    for move in reversed(written):
        try:
            now = next((job for job in holders.jobs() if str(job.id) == move["id"]), None)
            if now is not None and references.job_pin(now.action) == references.job_pin(move["action"]):
                holders.edit_job(move["id"], move["was"])
        except Exception:
            logger.error("skill batch: job %s could not be put back", move["id"], exc_info=True)
            stuck.append(move["name"] or move["id"])
    return stuck


def _archive_names(order: list[_Target]) -> dict[str, str]:
    """The folder each existing skill of the batch gets in the archive: its own name, numbered
    when another one took it (two skill roots can hold folders of one name, and ``bundles`` is
    where the bundle files go)."""
    taken, out = {"bundles"}, {}
    for target in order:
        if target.existing:
            name, n = target.live.name, 2
            while name.casefold() in taken:
                name, n = f"{target.live.name}-{n}", n + 1
            taken.add(name.casefold())
            out[target.name] = name
    return out


def _keep_originals(backup: Path, order: list[_Target], bundle_moves: list[dict]) -> None:
    """Copy every folder and bundle file the batch will change into the archive, first."""
    backup.mkdir(parents=True)
    kept = _archive_names(order)
    for target in order:
        if target.existing:
            shutil.copytree(target.live, backup / kept[target.name], symlinks=True)
            if _fingerprint(backup / kept[target.name]) != target.before_fp:
                raise OSError(f"{target.name} could not be copied whole")
    for move in bundle_moves:
        (backup / "bundles").mkdir(exist_ok=True)
        (backup / "bundles" / move["bundle"].path.name).write_bytes(move["bundle"].path.read_bytes())


def _undo_facts(order: list[_Target], deletes: dict[str, str | None], bundle_moves: list[dict],
                job_moves: list[dict], backup: Path, staged_fp: dict[str, str]) -> dict:
    """What :mod:`skills.umbrella` needs to undo this batch, after a restart too."""
    kept = _archive_names(order)
    return {
        "backup": str(backup), "stages": sorted({str(t.stage_root) for t in order if t.stage_root is not None}),
        "skills": [{"name": t.name, "folder": str(t.live), "kept": kept.get(t.name),
                    "staged": str(t.staged), "absorbed_into": deletes.get(t.name),
                    "change": "deleted" if t.deleted else "changed" if t.existing else "created",
                    "before_fp": t.before_fp, "after_fp": staged_fp.get(t.name),
                    "approved": bool(t.standing.get("approved"))} for t in order],
        "bundles": [{"slug": m["slug"], "name": m["name"], "file": m["bundle"].path.name,
                     "before": list(m["before"]), "after": list(m["after"])} for m in bundle_moves],
        "jobs": [{"id": m["id"], "name": m["name"], "was": m["was"], "action": m["action"]} for m in job_moves],
    }


def _bundle_drift(moves: list[dict], left: list[dict], allowed: Any) -> str | None:
    """The first bundle the owner approved a rewrite of that is no longer the one they saw:
    its members changed (``pin``), it now names a deleted skill it would not rewrite, or
    the apply would not rewrite it at all (its file no longer parses, it is gone, it no
    longer names the skill): every rewrite the review showed is part of the batch."""
    pins = allowed if isinstance(allowed, dict) else {}
    planned = {move["slug"]: move for move in moves}
    for slug in sorted(str(s) for s in allowed):
        move = planned.get(slug)
        if move is None:
            return slug
        pin = pins.get(slug)
        if pin is not None and pin != move["pin"]:
            return str(move["name"])
    for entry in left:
        if entry.get("slug") in allowed:
            return str(entry.get("name") or entry.get("slug"))
    return None


def references_pin(report: Any) -> str:
    """H147 — a digest of what a dry run said about its deletes (``references``): sent back as
    ``expect_references``, it holds the apply to the same list of what still names each one."""
    return hashlib.sha256(json.dumps(report or [], sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _combined(scans: list[tuple[str, Any]]) -> dict:
    from . import package_scan

    counts = {severity: sum(scan.counts[severity] for _, scan in scans) for severity in scans[0][1].counts}
    return {"verdict": package_scan.verdict_of(counts), "scanner": package_scan.SCANNER_VERSION, "counts": counts,
            "packages": {name: scan.summary() for name, scan in scans}}


def _cross_kernel(order: list[_Target], deletes: dict[str, str | None], bundle_moves: list[dict], actor: str, *,
                  delete_gate: Callable[[dict], str] | None, write_gate: Callable[[dict], str] | None,
                  admitted: list) -> None:
    """Every effect of the batch crosses the action kernel before any folder moves.

    A delete takes a skill away from what the hub can run: ``skill.install``, the gate an
    acquired install crosses. Every other write of a skill's bytes (a create, a patch, a
    supporting file, a related_skills migration, a bundle rewrite) is ``skill.generation``.
    H332: the latter carries the package check of each skill (``scan``: the worst verdict,
    and each skill's own in ``packages``).
    A DENY, or a gate that fails, refuses the whole batch; a QUEUE is the owner's decision
    this batch already carries (their route, their card). The hub's gate binds the kill
    switch, the autonomy policy and the audit (:func:`kernel.binding.make_action_kernel`
    without a loop breaker or a budget ledger, as every route caller binds it)."""
    from agents.core.acquisition.promotion import cross_skill_gate, hub_skill_kernel_gate

    requested_by = actor or "owner"
    asks: list[tuple[str, Callable[[dict], str], dict]] = []
    deleted = [t for t in order if t.deleted]
    if deleted:
        asks.append(("skill.install", delete_gate or hub_skill_kernel_gate("skill.install", title="Delete a skill"),
                     {"kind": "skill.install", "operation": "delete", "names": [t.name for t in deleted],
                      "absorbed_into": {t.name: deletes.get(t.name) for t in deleted},
                      "requested_by": requested_by, "risk_tier": 3, "reversible": True, "approval_mode": "owner"}))
    created = [t.name for t in order if not t.existing]
    changed = [t.name for t in order if t.existing and not t.deleted]
    if created or changed or bundle_moves:
        asks.append(("skill.generation",
                     write_gate or hub_skill_kernel_gate("skill.generation", title="Write skills in a batch"),
                     {"kind": "skill.generation", "action": "write", "operation": "batch", "agent": requested_by,
                      "created": created, "changed": changed,
                      "migrated": [t.name for t in order if t.migrated_for],
                      "bundles": [m["slug"] for m in bundle_moves], "requested_by": requested_by,
                      **({"scan": _combined([(t.name, a.scan) for t, a in admitted])} if admitted else {}),
                      "risk_tier": 3, "reversible": True, "approval_mode": "owner"}))
    for kind, gate, payload in asks:
        refused = cross_skill_gate(gate, payload)
        if refused == "kernel_denied":
            raise BatchError("skill_batch_kernel_denied", f"the action kernel refused the batch ({kind}), so "
                             "nothing was applied", hints=["a halt (the kill switch) or the autonomy policy refused it: "
                                                           "nothing changed; once it lifts, send the batch again "
                                                           "(a batch decided on its card is proposed again)"],
                             extra={"kernel_kind": kind})
        if refused:
            raise BatchError("skill_batch_kernel_error", f"the {kind} gate could not decide the batch, so nothing "
                             "was applied", hints=["try again"], extra={"kernel_kind": kind})


def _rewrite_bundles(moves: list[dict], written: list[tuple[Path, bytes]]) -> None:
    """Rewrite each planned bundle's members; ``written`` collects ``(file, old bytes)``
    as it goes so a failure can put every one back."""
    from . import bundles

    for move in moves:
        current = bundles.get(move["slug"])
        if current is None or list(current.skills) != move["before"]:
            raise RuntimeError(f"bundle {move['slug']!r} changed while the batch was applied")
        old = current.path.read_bytes()
        written.append((current.path, old))
        bundles.save(current.name, move["after"], description=current.description, overwrite=True)


def _restore_bundles(written: list[tuple[Path, bytes]]) -> list[str]:
    """Put back each rewritten bundle file; the files that could not be are returned."""
    from . import bundles

    stuck = []
    for path, data in reversed(written):
        try:
            bundles.restore_file(path, data)
        except Exception:
            logger.error("skill batch: bundle %s could not be put back", path, exc_info=True)
            stuck.append(str(path))
    return stuck


def fingerprints(operations: list[dict], loader: Any) -> dict[str, str | None]:
    """Each touched existing skill's tree fingerprint now (None for one a batch creates)."""
    out: dict[str, str | None] = {}
    skills = getattr(loader, "skills", {}) or {}
    for op in operations:
        name = op.get("name")
        if name in out or not isinstance(name, str):
            continue
        skill = skills.get(name) if op.get("action") != "create" else None
        try:
            out[name] = _fingerprint(Path(skill.path)) if skill is not None else None
        except Exception:
            out[name] = "unreadable"
    return out


def run_batch(operations: Any, loader: Any, *, create_root: Path | None = None, backup_dir: Path | None = None,
              dry_run: bool = False, expect: dict[str, str | None] | None = None,
              flagger: Callable[[str], bool] | None = None, may_see: Callable[[str], bool] | None = None,
              actor: str = "owner", holders: Any = None, delete_gate: Callable[[dict], str] | None = None,
              write_gate: Callable[[dict], str] | None = None, allow_bundles: dict[str, str | None] | None = None,
              exclude_batch: str | None = None, respect_pins: bool | None = None,
              archive_rows: bool = False, strict: bool = False, allow_jobs: dict[str, str] | None = None,
              journal: Callable[[dict], Any] | None = None, expect_references: str | None = None) -> dict:
    """Check, stage and (unless ``dry_run``) atomically apply ``operations``. Never raises.

    ``expect`` pins each touched skill to the tree fingerprint a reviewer saw (a governed
    batch): a skill that changed since makes the batch ``skill_batch_drifted``. ``flagger``
    refuses text that reads like an instruction to the model (the governed path).
    ``may_see`` (the governed path) says which loaded skills the caller may read: a create
    colliding with any other name is refused without a preview of what is there.

    H330 — a batch with a delete answers ``references``: per deleted skill, what it
    migrated to the ``absorbed_into`` skill and what it left (:func:`_report`).
    ``holders`` are where references live outside the skills tree (default: the live
    hub's, :func:`references.hub_holders`). Before anything moves the batch crosses the
    action kernel (:func:`_cross_kernel`): ``delete_gate`` is the ``skill.install`` gate a
    delete crosses and ``write_gate`` the ``skill.generation`` gate every other write
    crosses (default: the live hub's kernel). ``allow_bundles`` (a governed apply) maps
    the bundles the owner saw rewritten to their pins: only those are rewritten, and only
    while they are as the review showed them. ``exclude_batch`` is the batch being
    applied, never reported as a reference to itself. ``expect_references``
    (:func:`references_pin`) makes a delete whose ``references`` are no longer the ones that
    were checked ``skill_batch_drifted``.

    H349 — ``respect_pins``: whether the owner's pin stops a delete. By default it stops
    every batch but the owner's own (``actor == "owner"``: deleting a pinned skill there is
    the owner's act); the journey's forget passes True, as Hermes's journey refuses a pinned
    skill. The pin is checked when the delete is resolved and again, under the lock the pin
    write takes, immediately before the swap: a pin cannot land between that check and the
    move. A deleted skill's sidecar row is retired in the same hold: forgotten (a delete is
    a delete: pin, agent marker, origin and counters go, and a later skill of the name
    inherits nothing), or with ``archive_rows`` (the journey's forget, which archives) left
    as a tombstone bound to the removed bytes. A created skill's row starts fresh.

    H348 — ``strict`` (a consolidation, and an agent's batch with ``absorbed_into``): the scheduled
    jobs the review showed moved to the absorbing skill are moved too, a reference that cannot be moved refuses the batch, and
    a deleted skill's folder leaves only after every reference was read again. It needs
    ``backup_dir``: ``journal`` is handed what an undo needs before anything live changes.
    ``allow_jobs`` is for jobs what ``allow_bundles`` is for bundles. A dry run lists what
    still names each skill instead of refusing."""
    if respect_pins is None:
        respect_pins = actor != "owner"
    try:
        ops = normalize(operations)
    except BatchError as exc:
        return exc.payload()
    if flagger is not None:
        for index, op in enumerate(ops):
            for field in ("content", "new_string", "file_content"):
                value = op.get(field)
                if isinstance(value, str) and value and flagger(value):
                    return BatchError("skill_batch_flagged", f"operation {index}: {field} reads like an "
                                      "instruction to the model, so the batch is not recorded",
                                      index=index, op=op).payload()
    batch_id = uuid.uuid4().hex[:10]
    root = _skills_root(create_root)
    targets: dict[str, _Target] = {}
    keep = False
    record = contextlib.ExitStack()      # H346: one ledger entry per touched skill, closed at the end
    originals: Path | None = None        # H348: the archive copy made first, dropped unless the batch lands
    deletes: dict[str, str | None] = {}
    blocked: dict[str, str] = {}
    admitted: list = []
    with _BATCH_LOCK:
        try:
            try:
                last_index: dict[str, int] = {}
                for index, op in enumerate(ops):
                    if op["action"] == "create":
                        _generation_allowed(index, op, actor)
                    target = _resolve(op["name"], index, op, loader, targets, root, may_see)
                    if op["action"] == "delete" and target.existing and respect_pins:
                        _refuse_pinned(target, loader, index, op, owner=actor == "owner")
                    if target.stage_root is None:
                        _stage(target, batch_id)
                        if expect is not None and target.existing and expect.get(target.name) != target.before_fp:
                            raise BatchError("skill_batch_drifted", f"{target.name!r} changed after this batch was "
                                             "checked; nothing was applied", index=index, op=op,
                                             hints=["propose the batch again against the skill as it is now"])
                        if expect is not None and not target.existing and target.name not in expect:
                            raise BatchError("skill_batch_drifted", "the batch is not the one that was checked",
                                             index=index, op=op)
                    _apply_op(target, index, op)
                    last_index[op["name"]] = index
                deletes = _absorbers(ops, targets, loader, may_see)
                if deletes:
                    _migrate_related(deletes, targets, loader, batch_id, may_see=may_see, expect=expect,
                                     blocked=blocked)
                if expect is not None:
                    # A skill the review showed rewritten for a moved related_skills entry that this
                    # apply would not rewrite (it changed, was quarantined, gained a link) is drift,
                    # as it is for every skill an operation names: never dropped from the batch.
                    gone = sorted(name for name in expect if name not in targets)
                    if gone:
                        raise BatchError("skill_batch_drifted", f"{gone[0]!r} changed after this batch was checked "
                                         f"({blocked.get(gone[0]) or 'it no longer names the deleted skill'}); "
                                         "nothing was applied",
                                         hints=["propose the batch again against the skills as they are now"])
                for target in targets.values():
                    _final_check(target, loader, ops, last_index)
            except BatchError as exc:
                return exc.payload()
            except OSError as exc:
                logger.warning("skill batch: staging failed", exc_info=True)
                return BatchError("skill_batch_io", f"the batch could not be staged: {exc.strerror or exc}").payload()
            order = list(targets.values())
            if not dry_run:
                # Nothing live has changed yet: re-check no skill moved under the staging copy.
                for target in order:
                    if target.existing and _fingerprint(target.live) != target.before_fp:
                        return BatchError("skill_batch_drifted", f"{target.name!r} changed while the batch was "
                                          "staged; nothing was applied", hints=["try again"]).payload()
            try:
                scans = _score(order, ops, actor or "owner", dry_run=dry_run, admitted=admitted, write_gate=write_gate)
            except BatchError as exc:
                return exc.payload()
            shown_pin = getattr(getattr(loader, "_usage", None), "is_pinned", None)
            summary = [{"name": t.name, "change": "deleted" if t.deleted else "changed" if t.existing else "created",
                        # H349: the owner decides on this preview, so it says which of the
                        # skills it changes the owner has pinned.
                        **({"pinned": True} if t.existing and callable(shown_pin) and shown_pin(_usage_name(t))
                           else {}),
                        "files": _diffs(t), "lint": _lint(t),
                        **({"scan": scans[t.name]} if t.name in scans else {}),
                        **({"migrated_for": list(t.migrated_for)} if t.migrated_for else {})} for t in order]
            report: dict[str, Any] = {}
            bundle_moves: list[dict] = []
            job_moves: list[dict] = []
            found: Any = None
            if deletes:
                from . import references

                found = holders if holders is not None else references.hub_holders()
                deleted_skills = {name: (targets[name].skill, new) for name, new in deletes.items()}
                try:
                    bundle_moves, bundle_left = references.bundle_plan(
                        deleted_skills, (getattr(loader, "skills", {}) or {}).values(), found,
                        allowed=allow_bundles)
                except Exception:
                    logger.warning("skill batch: the skill bundles could not be read", exc_info=True)
                    if allow_bundles:
                        # The owner approved these bundle rewrites with the deletes: an apply that
                        # cannot make them is not the batch they approved, so it lands nothing.
                        return BatchError("skill_batch_bundles_unreadable", "the skill bundles this batch "
                                          "rewrites could not be read, so nothing was applied",
                                          hints=["try again; nothing changed"]).payload()
                    bundle_moves, bundle_left = [], [{"holder": "bundle", "skill": name, "unreadable": True}
                                                     for name in deletes]
                if allow_bundles:
                    drifted = _bundle_drift(bundle_moves, bundle_left, allow_bundles)
                    if drifted:
                        return BatchError("skill_batch_drifted", f"the bundle {drifted!r} changed after this batch "
                                          "was checked; nothing was applied",
                                          hints=["propose the batch again against the bundles as they are now"]
                                          ).payload()
                if strict:
                    try:
                        job_moves = references.job_plan(deleted_skills, found, allowed=allow_jobs)
                    except Exception:
                        logger.warning("skill batch: the scheduled jobs could not be read", exc_info=True)
                    changed_job = _job_drift(job_moves, allow_jobs, found) if allow_jobs else None
                    if changed_job:
                        return BatchError("skill_batch_drifted", f"the job {changed_job!r} changed after this batch "
                                          "was checked; nothing was applied",
                                          hints=["ask for a new consolidation against the job as it is now"]).payload()
                report["references"] = _report(deletes, targets, loader, found, may_see=may_see, blocked=blocked,
                                               bundle_moves=bundle_moves, bundle_left=bundle_left,
                                               exclude_batch=exclude_batch, job_moves=job_moves)
            if expect_references is not None and expect_references != references_pin(report.get("references")):
                return {**BatchError("skill_batch_drifted", "what still names the deleted skill changed after this "
                                     "batch was checked; nothing was applied",
                                     hints=["check it again and read what names it now"]).payload(), **report}
            if dry_run:
                pins = {t.name: (t.before_fp if t.existing else None) for t in order}
                # bundle_pins is for the ledger, never the model: a digest of a member list could
                # be matched against guesses at a member the caller may not see.
                return {"ok": True, "applied": False, "dry_run": True, "operations": len(ops), "skills": summary,
                        "fingerprints": pins, "bundle_pins": {m["slug"]: m["pin"] for m in bundle_moves},
                        **({"job_pins": {m["id"]: m["pin"] for m in job_moves}} if strict else {}), **report}
            if strict:
                refused = _still_referenced(report.get("references") or [])
                if refused is None and backup_dir is None:
                    refused = BatchError("skill_batch_no_archive", "no archive folder was given to keep the absorbed "
                                         "skills in, so nothing was applied")
                if refused is not None:
                    return {**refused.payload(), **report}
            # Again: the package check above can take seconds.
            for target in order:
                if target.existing and _fingerprint(target.live) != target.before_fp:
                    return BatchError("skill_batch_drifted", f"{target.name!r} changed while the batch was "
                                      "staged; nothing was applied", hints=["try again"]).payload()
            try:
                _cross_kernel(order, deletes, bundle_moves, actor, delete_gate=delete_gate, write_gate=write_gate,
                              admitted=admitted)
            except BatchError as exc:
                return {**exc.payload(), **report}
            staged_fp = {t.name: _fingerprint(t.staged) for t in order if not t.deleted}
            try:
                for target in order:
                    record.enter_context(mutation_ledger.mutation(
                        target.live, "delete" if target.deleted else "patch" if target.existing else "create",
                        actor=actor, origin="batch", group=batch_id, skill=_usage_name(target),
                        approvals=getattr(loader, "_approval_store", None)))
            except mutation_ledger.SkillLedgerError as exc:
                logger.warning("skill batch %s: the skill ledger could not record it", batch_id, exc_info=True)
                return {**BatchError("skill_batch_ledger_unavailable", "the skills as they are now could not be "
                                     f"kept in the skill ledger, so nothing was applied ({exc})",
                                     hints=["nothing changed"], extra={"ledger_reason": exc.reason}).payload(),
                        **report}
            if strict:
                originals = Path(backup_dir) / f"{time.strftime('%Y%m%dT%H%M%S')}-{batch_id}"
                try:
                    _keep_originals(originals, order, bundle_moves)
                    if journal is not None:
                        journal(_undo_facts(order, deletes, bundle_moves, job_moves, originals, staged_fp))
                except Exception as exc:
                    logger.warning("skill batch %s: the originals could not be kept", batch_id, exc_info=True)
                    return {**BatchError("skill_batch_archive_failed", "the skills as they are now could not be copied "
                                         f"to the archive first ({type(exc).__name__}), so nothing was applied",
                                         hints=["nothing changed; free disk space or fix the data folder's "
                                                "permissions, then ask again"]).payload(), **report}
            # H349 (review M4): the pin check that counts, and the swap, in one hold of the
            # sidecar's lock. A pin written before this point is seen here; one asked for
            # during the swap waits and is then answered against what is installed.
            removed = [t for t in order if t.deleted and t.existing]
            hold = getattr(getattr(loader, "_usage", None), "removal", None)
            with (hold([_usage_name(t) for t in removed], respect_pins=respect_pins) if callable(hold)
                  else contextlib.nullcontext()) as held:
                if held is not None and held.blocked:
                    stopped = [t.name for t in removed if _usage_name(t) in held.blocked]
                    return {**_pinned_error(stopped, owner=actor == "owner").payload(), **report}
                warnings: list[str] = []
                try:
                    settled = _settle_created(loader, order, actor)
                except Exception:
                    logger.warning("skill batch %s: the usage sidecar could not record the created skills",
                                   batch_id, exc_info=True)
                    if actor != "owner":
                        # The safety property is about skills the agent makes: one whose
                        # record cannot be kept is not created (it would read as nobody's,
                        # or inherit what an earlier holder of the name left).
                        return {**BatchError(
                            "skill_batch_usage_unavailable", "the usage sidecar could not be written, so the "
                            "new skill's record (who made it, and that it is not pinned) could not be kept; "
                            "nothing was applied",
                            hints=["nothing changed. The usage sidecar (learning/skill_usage.json in the data "
                                   "folder) has to be writable first: free disk space or fix its permissions, "
                                   "then propose the batch again; the owner can create the skill from their "
                                   "own batch meanwhile"]).payload(), **report}
                    # The owner's own act is not blocked by telemetry: the skill is created,
                    # and its record is made when the loader next registers it.
                    settled = []
                    warnings.append("the usage sidecar could not be written: the new skill's usage record "
                                    "could not be started. If an earlier skill left a row under this name "
                                    "(its counters, pin or agent marker), the new skill takes that row over")
                swapped: list[_Target] = []
                rewritten: list[tuple[Path, bytes]] = []
                edited_jobs: list[dict] = []
                failure = ""
                # H348: a consolidation's absorbed folders leave last, after the check below.
                leaving = [t for t in order if strict and t.deleted]
                try:
                    for target in order:
                        if target not in leaving:
                            _swap(target)
                            swapped.append(target)
                    for target in order:
                        _renew(target, loader, staged_fp.get(target.name, ""))
                    if strict and deletes:
                        _load_absorbers(loader, [t for t in order if not t.existing],
                                        {new for new in deletes.values() if new})
                    _rewrite_bundles(bundle_moves, rewritten)
                    if strict and deletes:
                        _rewrite_jobs(job_moves, found, edited_jobs)
                        refused = _still_referenced(still_named(deleted_skills, loader, found,
                                                                exclude_batch=exclude_batch))
                        if refused is not None:
                            raise refused
                    for target in leaving:
                        _swap(target)
                        swapped.append(target)
                except Exception as exc:
                    failure = f"{type(exc).__name__}: {exc}"
                    exc_said = exc if isinstance(exc, BatchError) else None
                    logger.warning("skill batch %s: swap failed; rolling back %d skill(s)", batch_id, len(swapped),
                                   exc_info=True)
                    bundles_stuck = _restore_bundles(rewritten)
                    jobs_stuck = _restore_jobs(edited_jobs, found)
                    if strict:
                        for target in order:
                            if not target.existing:
                                (getattr(loader, "skills", {}) or {}).pop(target.name, None)
                                gone = getattr(getattr(loader, "_usage", None), "unregister", None)
                                if callable(gone):
                                    gone(target.name)
                    _unsettle(loader, settled)
                    undone, stuck = [], []
                    for target in reversed(swapped):
                        try:
                            _unswap(target, loader)
                            undone.append(target.name)
                        except Exception:
                            logger.error("skill batch %s: %s could not be rolled back (old copy at %s)", batch_id,
                                         target.name, target.old, exc_info=True)
                            stuck.append(target.name)
                    said = exc_said or BatchError(
                        "skill_batch_apply_failed", "the batch could not be applied, so every touched skill was put "
                        f"back as it was ({failure})", hints=["nothing changed; the batch can be sent again"])
                    payload = {**said.payload(rolled_back=list(reversed(undone))), **(report if exc_said else {})}
                    if jobs_stuck:
                        payload["jobs_not_rolled_back"] = jobs_stuck
                        payload["detail"] = (f"the batch failed and the scheduled job(s) {', '.join(jobs_stuck)} could "
                                             f"not be put back ({failure})")
                    if rewritten:
                        payload["bundles_rolled_back"] = [str(p) for p, _d in rewritten if str(p) not in bundles_stuck]
                    if bundles_stuck:
                        payload["bundles_not_rolled_back"] = bundles_stuck
                        payload["detail"] = (f"the batch failed and the bundle file(s) {', '.join(bundles_stuck)} could "
                                             f"not be put back ({failure})")
                    if stuck:
                        keep = True
                        payload["not_rolled_back"] = stuck
                        payload["detail"] = f"the batch failed and {', '.join(stuck)} could not be put back ({failure})"
                        return payload        # the staging (with the old copies) is kept for the owner
                    return payload
                except BaseException:
                    keep = True               # the hub is stopping mid-swap: the old folders must stay on disk
                    raise
                for target, admission in admitted:
                    admission.placed("changed" if target.existing else "created")
                if held is not None:
                    for target in removed:
                        try:
                            if archive_rows:
                                # A tombstone bound to the bytes that left: only they get the
                                # row back if the owner moves the backup into the skills folder.
                                held.retire(_usage_name(target),
                                            getattr(target.skill, "source_fingerprint", None) or "")
                            else:
                                held.forget(_usage_name(target))
                        except Exception:
                            logger.warning("skill batch: the usage row of %s could not be retired", target.name,
                                           exc_info=True)
                            # Said, not swallowed: the skill is gone, its row is not yet.
                            warnings.append(f"the usage sidecar could not be written: the usage row of "
                                            f"{target.name} (its pin and counters) is still in the file and "
                                            "is removed when the sidecar can next be written")
                if not archive_rows:
                    # H342: a skill deleted for good takes its stored setup values with it
                    # (an archived one keeps them; they stay bound to its install).
                    from . import skill_secrets

                    for target in removed:
                        skill_secrets.forget_skill(_usage_name(target))
            backup, originals = originals, None      # landed: the copies made first are the archive
            if backup is None and backup_dir is not None and any(t.existing for t in order):
                backup = Path(backup_dir) / f"{time.strftime('%Y%m%dT%H%M%S')}-{batch_id}"
                kept = _archive_names(order)
                for target in order:
                    if target.existing and target.old is not None and target.old.exists():
                        try:
                            backup.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(target.old), str(backup / kept[target.name]))
                        except OSError:
                            logger.warning("skill batch: the old %s could not be archived", target.name,
                                           exc_info=True)
                # H330: a rewritten bundle's old bytes go beside the old folders, so the whole
                # batch can be undone from the archive.
                for path, data in rewritten:
                    try:
                        (backup / "bundles").mkdir(parents=True, exist_ok=True)
                        (backup / "bundles" / Path(path).name).write_bytes(data)
                    except OSError:
                        logger.warning("skill batch: the old bundle %s could not be archived", path, exc_info=True)
            _reload(loader, order)
            _note_patched(loader, order)
            return {"ok": True, "applied": True, "dry_run": False, "batch_id": batch_id, "operations": len(ops),
                    "skills": summary, **report, **({"backup": str(backup)} if backup else {}),
                    **({"warnings": warnings} if warnings else {})}
        finally:
            record.close()
            for _, admission in admitted:
                admission.close()              # settled already when the batch landed
            if not keep:
                _cleanup(list(targets.values()))
                if originals is not None:
                    shutil.rmtree(originals, ignore_errors=True)


# ── the governed path: a batch the model proposes, the owner decides ─────────────────

STATUS_PENDING, STATUS_APPLIED, STATUS_REJECTED, STATUS_FAILED, STATUS_SUPERSEDED = (
    "pending", "applied", "rejected", "failed", "superseded")
#: H348: a consolidation being applied (one a crash cut short stays so until it is undone), one
#: whose undo began (and stays so until it is finished), and one that was undone.
STATUS_APPLYING, STATUS_UNDOING, STATUS_UNDONE = "applying", "undoing", "undone"


class SkillBatchStore(JsonStore):
    """Durable ledger of batches the model proposed: their operations, the trees they were
    checked against, the dry run's diffs, and the one approval card that decides each."""

    def __init__(self, path: str | Path | None = None) -> None:
        super().__init__(path)
        self._apply_lock = threading.Lock()

    def _serialize(self):
        return {"batches": self._items}

    def _deserialize(self, raw) -> None:
        items = raw.get("batches", {}) if isinstance(raw, dict) else {}
        self._items = items if isinstance(items, dict) else {}

    def propose(self, operations: list[dict], *, expect: dict, preview: list[dict], origin: str,
                references: list[dict] | None = None, bundle_pins: dict[str, str] | None = None,
                **more: Any) -> dict:
        """Record a checked batch. ``references`` (H330) is what its deletes migrate and
        leave, as the dry run found them: the owner reviews it with the diffs. The bundles
        it migrates (``bundle_pins``: slug to the members' digest the dry run saw) are the
        only ones the applied batch may rewrite, and only while they are unchanged. ``more``
        are a consolidation's own facts (H348: ``job_pins``, ``umbrella``, ``held``, ``drafted``)."""
        with self._lock:
            for rec in self._items.values():
                if (rec.get("status") == STATUS_PENDING and rec.get("operations") == operations
                        and rec.get("expect") == expect):
                    return dict(rec)
            bid = f"sb-{uuid.uuid4().hex[:10]}"
            rec = {"id": bid, "origin": origin, "operations": operations, "expect": expect,
                   "skills": list(expect), "preview": preview, "status": STATUS_PENDING, "ts": time.time()}
            if references:
                rec["references"] = references
            if bundle_pins:
                rec["bundle_pins"] = dict(bundle_pins)
            rec.update({k: v for k, v in more.items() if v})
            self._items[bid] = rec
            self._save()
            return dict(rec)

    def get(self, batch_id: str) -> dict | None:
        with self._lock:
            rec = self._items.get(batch_id)
            return dict(rec) if rec else None

    def list(self, status: str | None = None) -> list[dict]:
        with self._lock:
            out = [dict(r) for r in self._items.values() if status is None or r.get("status") == status]
        return sorted(out, key=lambda r: r.get("ts", 0.0))

    def mark(self, batch_id: str, status: str, **fields) -> dict | None:
        with self._lock:
            rec = self._items.get(batch_id)
            if rec is None:
                return None
            rec["status"] = status
            rec["decided_ts"] = time.time()
            rec.update(fields)
            self._save()
            return dict(rec)

    def queue_card(self, batch_id: str, queue, *, agent: str, summary: str) -> str | None:
        """Queue the batch's one approval card and bind it: only that card decides it."""
        rec = self.get(batch_id)
        if rec is None or rec.get("status") != STATUS_PENDING or queue is None:
            return None
        if rec.get("card"):
            return rec["card"]
        item = queue.request({"tool": CARD_TOOL, "agent": agent, "summary": summary,
                              "args": {"batch_id": batch_id, "skills": rec.get("skills", [])}})
        card = str((item or {}).get("id") or "")
        if card:
            with self._lock:
                live = self._items.get(batch_id)
                if live is not None:
                    live["card"] = card
                    self._save()
        return card or None

    def supersede_older(self, record: dict, queue=None) -> None:
        """One pending batch per origin: a newer one replaces the older, its card withdrawn."""
        for older in self.list(STATUS_PENDING):
            if older["id"] != record["id"] and older.get("origin") == record.get("origin"):
                self.mark(older["id"], STATUS_SUPERSEDED)
                if older.get("card") and queue is not None:
                    try:
                        queue.decide(older["card"], False, by="superseded")
                    except Exception:
                        logger.debug("superseded batch card %s not withdrawn", older["card"], exc_info=True)

    def decide(self, batch_id: str, card: str, queue: Any, loader: Any, *, create_root: Path | None = None,
               backup_dir: Path | None = None, holders: Any = None,
               delete_gate: Callable[[dict], str] | None = None,
               write_gate: Callable[[dict], str] | None = None) -> dict:
        """The owner's decision on ``card``, read from the approval ``queue`` itself (never
        from a caller's claim — review-H665 #2): an approved card applies the batch now,
        against the trees it was checked on; a rejected or expired card closes it. Only the
        bound card decides."""
        with self._apply_lock:
            rec = self.get(batch_id)
            if rec is None or not card or rec.get("card") != card:
                return {"ok": False, "reason": "not_this_batch_card"}
            if rec.get("status") != STATUS_PENDING:
                return {"ok": False, "reason": f"not_pending:{rec.get('status')}"}
            getter = getattr(queue, "get", None)
            item = getter(card) if callable(getter) else None
            if not isinstance(item, dict) or item.get("tool") != CARD_TOOL:
                return {"ok": False, "reason": "not_this_batch_card"}
            status = str(item.get("status") or "")
            if status == "pending":
                return {"ok": False, "reason": "card_not_decided"}
            if status != "approved":
                self.mark(batch_id, STATUS_REJECTED)
                return {"ok": True, "applied": False, "status": STATUS_REJECTED}
            # H330: the bundles a governed batch may rewrite are the ones its review showed,
            # pinned to the members it showed them with.
            shown: dict[str, str | None] = {str(m.get("slug")): None for ref in rec.get("references") or []
                                            for m in ref.get("migrated") or [] if m.get("holder") == "bundle"}
            pins = rec.get("bundle_pins")
            if isinstance(pins, dict):
                shown.update({str(k): str(v) for k, v in pins.items()})
            # H348: a consolidation retires a skill only once nothing names it, keeps its usage
            # row and setup values with the archived folder, and says what it does before it does it.
            # An agent's batch that puts one skill in another's place is held to the first part too:
            # what the hub could not move for it is the owner's or the agent's to change first.
            strict = rec.get("origin") == CONSOLIDATION_ORIGIN
            more = {"strict": True, "allow_jobs": dict(rec.get("job_pins") or {}), "archive_rows": True,
                    "journal": lambda facts: self.mark(batch_id, STATUS_APPLYING, undo=facts)} if strict else {}
            if not strict and str(rec.get("origin") or "").startswith("agent:") and any(
                    op.get("action") == "delete" and op.get("absorbed_into") for op in rec["operations"]):
                more = {"strict": True, "allow_jobs": {}}
            out = run_batch(rec["operations"], loader, create_root=create_root, backup_dir=backup_dir,
                            expect=rec.get("expect") or {}, actor=str(rec.get("origin") or "agent"),
                            allow_bundles=shown, exclude_batch=batch_id, holders=holders, delete_gate=delete_gate,
                            write_gate=write_gate, **more)
            if out.get("ok"):
                self.mark(batch_id, STATUS_APPLIED, backup=out.get("backup"))
            else:
                self.mark(batch_id, STATUS_FAILED, reason=out.get("reason"), detail=out.get("detail"),
                          **({"undo": None} if strict and not out.get("not_rolled_back") else {}))
            return out

    def sync_rejections(self, queue) -> None:
        """A card rejected by another path (a group reject, a reset), or expired, closes its batch."""
        lister = getattr(queue, "list", None)
        if not callable(lister):
            return
        try:
            rejected = {str(i.get("id")) for status in ("rejected", "expired") for i in lister(status)
                        if i.get("tool") == CARD_TOOL}
        except Exception:
            return
        for rec in self.list(STATUS_PENDING):
            if rec.get("card") in rejected:
                self.mark(rec["id"], STATUS_REJECTED)


__all__ = [
    "ACTIONS", "ALLOWED_SUBDIRS", "CARD_TOOL", "CONSOLIDATION_ORIGIN", "MAX_OPS", "BatchError", "SkillBatchStore",
    "blocking", "file_preview", "fingerprints", "normalize", "run_batch", "scan_note", "still_named",
]
