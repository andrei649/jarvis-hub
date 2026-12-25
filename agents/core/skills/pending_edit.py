"""The owner's edit of a skill that still waits for review (H417).

A skill Nerva drafted, or an agent proposed, could be read whole before approval but not
corrected: the owner approved a sentence that was wrong, or threw all of it away. Here its
description and its steps are replaced while it waits. Nothing is approved by an edit: the
folder keeps its ``PENDING_REVIEW``, its fingerprint changes with its text, and the approval
takes only the fingerprint of what was read last.

Only the document the generator writes (``SkillLoader._generate_skill``) is editable: a
folder with instructions alone, one ``> description`` line, and ``## Steps`` with numbered
lines to the end. Anything else is reviewed as it is.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import mutation_ledger, package_scan, signing
from .procedure_revision import _STEP

logger = logging.getLogger("jarvis.skills.pending_edit")

_FILES = frozenset({"SKILL.md", "PENDING_REVIEW", "PROCEDURE_REQUEST"})
_STEPS = re.compile(r"^## Steps\n", re.MULTILINE)
_DESCRIPTION = re.compile(r"^> ([^\n]*)$", re.MULTILINE)


class PendingEditRefused(ValueError):
    """Nothing was changed: ``reason`` is a code, the text says why."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class Draft:
    folder: Path
    description: str
    steps: list[str]
    fingerprint: str
    before: str         # the document up to the description's text, and from it to the first step
    between: str


def read(loader, name: str) -> Draft | None:
    """The editable words of the pending skill *name*, or None when it has none."""
    folder = loader._pending_skill_dir(name)
    if folder is None:
        return None
    try:
        entries = list(folder.iterdir())
        if ({"SKILL.md", "PENDING_REVIEW"} - {item.name for item in entries}
                or any(item.name not in _FILES or item.is_symlink() or not item.is_file() for item in entries)):
            return None
        snapshot = signing.source_snapshot(folder)
        raw = snapshot.read_bytes("SKILL.md")
        text = raw.decode("utf-8") if raw is not None else ""
    except (OSError, UnicodeError, ValueError):
        return None
    heads, lines = list(_STEPS.finditer(text)), list(_DESCRIPTION.finditer(text))
    if len(heads) != 1 or len(lines) != 1 or lines[0].end() > heads[0].start():
        return None
    steps = []
    for number, line in enumerate(text[heads[0].end():].splitlines(), 1):
        step = _STEP.fullmatch(line)
        if step is None or int(step.group(1)) != number:
            return None
        steps.append(step.group(2))
    if not steps:
        return None
    return Draft(folder, lines[0].group(1), steps, snapshot.fingerprint, text[:lines[0].start(1)],
                 text[lines[0].end(1):heads[0].end()])


def change(loader, name: str, description: str, steps: list[str], expected_fingerprint: str) -> Draft:
    """Replace the description and the steps of the pending skill *name* and read it back.
    *expected_fingerprint* is of the text the owner edited; another one means it changed
    since, or was decided. Raises :class:`PendingEditRefused`; the old text then stands."""
    from agents.core.security.quarantine import detect_injection_normalized

    from .proposals import _write_atomic
    from .validate import validate_skill_md

    with loader._generation_lock:
        draft = read(loader, name)
        if draft is None:
            raise PendingEditRefused("not_editable", "This skill no longer waits for review, or its text is not in the "
                                     "form that can be edited here.")
        if draft.fingerprint != expected_fingerprint:
            raise PendingEditRefused("reviewed_source_changed", "The skill changed after you opened it. Read it again.")
        text = draft.before + description + draft.between + "".join(
            f"{number}. {step}\n" for number, step in enumerate(steps, 1))
        problems = validate_skill_md(text)
        if problems:
            raise PendingEditRefused("invalid", "; ".join(str(problem) for problem in problems))
        if detect_injection_normalized(" ".join([description, *steps])):
            raise PendingEditRefused("unsafe_procedure", "A sentence reads like an order to override the assistant's own "
                                     "rules. Word it as a step of the task.")
        data = text.encode("utf-8")
        files, odd = package_scan.tree_with(draft.folder, {"SKILL.md": data})
        try:
            admission = package_scan.admit(
                [item for item in files if item[0] != "PENDING_REVIEW"], odd=odd, name=draft.folder.name,
                source="owner_edit", trust=package_scan.AGENT_CREATED,
                gate=lambda scanned: loader._generation_kernel_refusal(
                    {"action": "patch", "agent": "owner", "name": draft.folder.name, "command_name": name,
                     "requested_by": "owner", "quarantined": True, "risk_tier": 1, "reversible": True, **scanned},
                    title="Edit a skill that waits for review"))
        except package_scan.PackageRefused as exc:
            raise PendingEditRefused(exc.reason, "The hub's checks refused this text.") from exc
        try:
            with mutation_ledger.mutation(draft.folder, "patch", actor="owner", approvals=loader._approval_store):
                # Decided or changed by another hand since the read above: then not written over.
                if (not (draft.folder / "PENDING_REVIEW").is_file()
                        or signing.source_snapshot(draft.folder).fingerprint != expected_fingerprint):
                    raise PendingEditRefused("reviewed_source_changed",
                                             "The skill changed after you opened it. Read it again.")
                _write_atomic(draft.folder / "SKILL.md", data)
                admission.placed()
        finally:
            admission.close()
        try:
            with (draft.folder / "PENDING_REVIEW").open("a", encoding="utf-8") as note:
                note.write(f"edited_by_owner={datetime.now(UTC).isoformat()}\n")
        except OSError:
            logger.warning("the review note of %s could not name the edit", draft.folder.name, exc_info=True)
        loader._load_skill(draft.folder)
        changed = read(loader, name)
    if changed is None or changed.steps != steps or changed.description != description:
        raise PendingEditRefused("not_editable", "The skill was decided while it was being saved.")
    return changed


__all__ = ["Draft", "PendingEditRefused", "change", "read"]
