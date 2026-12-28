"""references.py — what still names a skill a batch deletes (H330).

Hermes' ``skill_manage`` delete takes ``absorbed_into``: the skill that took the deleted
one's place, and its cron jobs' ``skills`` links move to it. In Nerva a skill is named
from more places than a cron job, so a delete in a batch (:mod:`skills.batch`) asks every
holder that can name a skill, and each answer is either *migrated* to the absorbing skill
or *reported* where it is, so nothing is left pointing at a skill that is gone without
anyone being told:

* **other skills** — ``related_skills`` (top-level or ``metadata.hermes``) is a structured
  link: with ``absorbed_into`` it is rewritten in the same atomic batch, on that skill's
  staging copy, and shown in the batch's diff like any edit (:func:`rewrite_related`).
  Only a list of names is rewritten, entry for entry; a value that is not one (a mapping
  or a boolean among the items, a scalar ``a, b``) is reported, never coerced. A skill
  the batch may not edit (shipped with Nerva, awaiting review in CDX-8 quarantine,
  linked, unreadable, or hidden from the caller) is reported instead. Prose
  that names the deleted skill is reported with its lines (:func:`mention_lines`): text
  is not rewritten by guesswork, the model or the owner patches it in the same batch.
* **bundles** (H026) — a member that resolves to the deleted skill (by name in any case,
  or by path, :func:`bundles.find_member`) is rewritten to the absorbing one when the
  batch lands, inside the same all-or-nothing apply. A bundle file the folder read
  skipped is reported as not checked.
* **scheduled jobs** — a Nerva job has no skill link field (``skills`` is refused at
  intake, ``jobs_health`` lists it as unsupported); a job whose prompt, message, title or
  payload names the skill is reported with its id and field. A consolidation (H348) also
  moves a job's text to the umbrella (:func:`job_plan`), but only where the text names the
  skill *as* a skill (:func:`rewrite_job_text`); any other mention stays reported. A job an
  agent suggested, new or changed, that waits for the owner is reported while it does.
* **quick commands** — an alias or a fixed command that names the skill is reported.
* **the load set** (H285 ``loadset.skills_disabled`` / ``skills_only``) and **the skill
  switches** (H329 ``skills.disabled`` / ``channel_disabled`` / ``agent_disabled``) — reported, never
  rewritten: moving an entry to another skill would switch that skill off, or let a skill
  load that the owner's list kept out, so the owner decides. A ``skills_only`` list that
  will not load the absorbing skill is called out.
* **pending skill proposals and batches** that touch the skill (they can no longer apply) or
  whose new text names it — reported.
* **every other text the hub keeps for a model** (H348, :mod:`skills.stored_text`): webhook
  prompts, a channel's instructions, rooms, workflows, unfinished work, personas, core memory,
  project files, the owner's scripts — reported with its place, never rewritten.

A name is found as the hub resolves it: in any case, ``-`` and ``_`` alike (``/docker_push`` is
docker-push), and with its words apart where the text calls it a skill ("the docker push skill").
A skill can also be run without its name, by a word its SKILL.md declares under ``commands:``. A
webhook, a repeating prompt, a workflow step or a quick command that opens with such a word is
reported with that word.

What could not be read is an ``unreadable`` entry, never silence: a consolidation keeps the
skill active on it.

Everything here reads; the only writes are the two migrations, both made by
:func:`skills.batch.run_batch` inside its staging and swap.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
from collections.abc import Callable, Container, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.skills.references")

#: What one delete's report lists before it counts the rest.
MAX_LEFT = 50
#: Lines of one file a mention entry names.
MAX_LINES = 5
_SKILL_FILE = "SKILL.md"
#: The holder of a text kept by another profile of this installation (:mod:`skills.stored_text`).
OTHER_PROFILE = "other_profile"
_KEY_RE = re.compile(r"^(\s*)related_skills\s*:(.*)$")
_PLAIN_RE = re.compile(r"^[a-z][a-z0-9._-]*$")
_YAML_WORDS = frozenset({"true", "false", "yes", "no", "on", "off", "null", "y", "n"})


def command_words(skill: Any) -> set[str]:
    """The words of ``commands:`` in a skill's SKILL.md. A message that opens with one runs the
    skill (:meth:`SkillLoader.parse_command`) without naming it."""
    return {str(meta["command"]).strip() for meta in getattr(skill, "commands_meta", None) or []
            if isinstance(meta, dict) and isinstance(meta.get("command"), str) and meta["command"].strip()}


#: The stored texts that are sent like a typed message, so that a command word at their start runs a skill.
_TYPED = frozenset({"webhook", "loop", "workflow"})
_TYPED_ELSEWHERE = re.compile(r": (webhooks\.json|sessions/session_meta\.json|workflows/.*|settings\.db)$")


def _called(text: str, words: Iterable[str]) -> str:
    """The word of ``words`` that a line of ``text`` opens with, "" when none does."""
    found = re.search(rf"^[ \t]*(?P<n>{'|'.join(re.escape(w) for w in sorted(words, key=len, reverse=True))})(?=\s|$)",
                      text, re.IGNORECASE | re.MULTILINE) if words else None
    return found.group("n") if found else ""


def identities(skill: Any) -> set[str]:
    """The names a skill is referred to by: its manifest name and its folder."""
    out = {str(getattr(skill, "name", "") or "")}
    path = getattr(skill, "path", None)
    if path is not None:
        out.add(Path(path).name)
    out.discard("")
    return out


def _spelled(name: str, between: str) -> str:
    """A pattern for ``name`` with ``-`` and ``_`` read as one separator, as the hub reads them
    (:func:`bundles.slugify`: the chat menus publish ``docker-push`` as ``/docker_push``)."""
    return between.join(re.escape(part) for part in re.split(r"[\s_-]+", name))


def _any_of(names: Iterable[str], *, spaced: bool = False) -> str:
    """One alternation of ``names``, longest first. A space separates only in a name that has
    one, or with ``spaced``: "docker push" alone is a command, not the skill docker-push."""
    return "|".join(_spelled(n, r"[\s_-]+" if spaced or re.search(r"\s", n) else r"[-_]+")
                    for n in sorted(names, key=len, reverse=True))


_QUOTE = r"[\"'`]"
#: Where a name may start and end. An escape as it stands in a source file ("\\nalpha") is no
#: letter of the name, and separators around it (``_alpha_``, ``/alpha_``) belong to no other name.
_START = r"(?:(?<![A-Za-z0-9_.\-])|(?<=\\[nrt]))[-_]*"
#: A dot continues a name (``alpha.py``), except where the next sentence starts right after it.
_END = r"[-_]*(?![A-Za-z0-9_\-]|\.(?!(?-i:[A-Z][a-z]))[A-Za-z0-9])"


def _token_re(names: Iterable[str]) -> re.Pattern:
    # Any case, as bundle members and switch lists are matched: prose and job prompts
    # write a skill's name the way a sentence does ("Run the Alpha skill"). A reported
    # line the owner reads and keeps costs less than a reference nobody is told about.
    return re.compile(rf"{_START}(?P<n>{_any_of(names)}){_END}", re.IGNORECASE)


def _said_as_a_skill(names: Iterable[str]) -> list[str]:
    """Patterns for a name the text itself calls a skill, its words apart or not: ``docker push
    skill``, ``skill "docker push"``, ``skill_view(docker push)``."""
    one = _any_of(names, spaced=True)
    return [
        rf"skill_view\(\s*(?:name\s*=\s*)?{_QUOTE}?(?P<n>{one}){_QUOTE}?\s*\)",
        rf"(?<![A-Za-z0-9_.\-/])(?P<n>{one}){_QUOTE}?\s+skill(?![A-Za-z0-9_])",
        rf"(?<![A-Za-z0-9_])skills?(?:-?[a-z]{{1,4}})?:?\s+{_QUOTE}(?P<n>{one}){_QUOTE}",
    ]


def _mentions(text: str, names: Iterable[str]) -> set[tuple[int, int]]:
    """Where ``text`` names one of ``names``: each as the span of the name itself."""
    names = [n for n in names if n]
    if not names or not text:
        return set()
    found = {match.span("n") for match in _token_re(names).finditer(text)}
    apart = [n for n in names if re.search(r"[\s_-]", n.strip("_- "))]
    if apart and "skill" in text.lower():
        bare = rf"(?<![A-Za-z0-9_])skills?(?:-?[a-z]{{1,4}})?:?\s+(?P<n>{_any_of(apart, spaced=True)}){_END}"
        for form in [*_said_as_a_skill(apart), bare]:
            found |= {match.span("n") for match in re.finditer(form, text, re.IGNORECASE)}
    return found


def mention_lines(text: str, names: Iterable[str]) -> list[int]:
    """1-based lines of ``text`` that name any of ``names`` as a whole word, in any case and with
    ``-`` or ``_`` between its words."""
    lines, line, at = [], 1, 0
    for start, _end in sorted(_mentions(text, names)):
        line, at = line + text.count("\n", at, start), start
        if not lines or lines[-1] != line:
            lines.append(line)
    return lines


def views(text: str, names: Iterable[str]) -> bool:
    """Whether ``text`` loads one of ``names`` with ``skill_view``."""
    names = _spoken(names)
    return bool(names) and re.search(_said_as_a_skill(names)[0], text, re.IGNORECASE) is not None


@dataclass(frozen=True)
class Named:
    """One installed skill, read whole to see which others it names: its code and every
    supporting file too. ``unread`` is each file that was not read, with why."""

    name: str
    files: list[tuple[str, str]]
    unread: list[tuple[str, str]]

    def related(self) -> list[str]:
        """The names its related_skills list."""
        md = next((text for rel, text in self.files if rel == _SKILL_FILE), None)
        return related_names(md) if md is not None else []

    def mentions(self, ids: Iterable[str]) -> list[tuple[str, list[int]]]:
        """``(file, lines)`` of each file that names one of ``ids``."""
        ids = _spoken(ids)
        return [(rel, lines) for rel, lines in ((rel, mention_lines(text, ids)) for rel, text in self.files) if lines]

    def not_checked(self) -> list[dict]:
        return [{"holder": "skill", "name": self.name, "field": "text", "file": f"{self.name}/{rel}",
                 "unreadable": True, "why": why} for rel, why in self.unread]


def read_skill(name: str, folder: Path | None) -> Named:
    from .stored_text import folder_texts

    return Named(name, *folder_texts(folder))


def not_loaded(loader: Any, touched: Iterable[Path] = ()) -> list[tuple[str, Path]]:
    """``(name, folder)`` of the skills installed beside the loaded ones but not loaded (the
    owner's load set, safe mode, a sandbox-only package): each can come back and still name
    another. ``touched`` are folders the caller accounts for itself."""
    from .loader import skill_roots

    loaded = [Path(skill.path) for skill in (getattr(loader, "skills", {}) or {}).values()]
    known = {os.path.realpath(path) for path in [*loaded, *touched]}
    out = []
    for root in {os.path.realpath(path): path for path in [*skill_roots(), *(p.parent for p in loaded)]}.values():
        if not Path(root).is_dir():
            continue
        for folder in sorted(Path(root).iterdir()):
            if (not folder.name.startswith(".") and (folder / _SKILL_FILE).is_file()
                    and os.path.realpath(folder) not in known):
                out.append((folder.name, folder))
    return out


# ── related_skills: the structured link a skill carries ─────────────────────────────

def _related_raw(fm: dict | None) -> dict[str, Any]:
    """``{"top": value, "hermes": value}``: each related_skills key present, as parsed."""
    out: dict[str, Any] = {}
    if not isinstance(fm, dict):
        return out
    if "related_skills" in fm:
        out["top"] = fm.get("related_skills")
    metadata = fm.get("metadata")
    hermes = metadata.get("hermes") if isinstance(metadata, dict) else None
    if isinstance(hermes, dict) and "related_skills" in hermes:
        out["hermes"] = hermes.get("related_skills")
    return out


def _names_only(value: Any) -> bool:
    """Whether a related_skills value is a list of names and nothing else: every item a
    string. Only such a list is rewritten, item for item; any other value (a mapping or a
    boolean among the items, a scalar ``a, b`` list) is left as it is and reported."""
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _names(value: Any) -> list[str]:
    """The names one related_skills value lists: each entry of a list of names, stripped
    as the loader reads it, however long the list; any other value as the loader's view
    (:func:`frontmatter.str_list`) reads it."""
    from .frontmatter import str_list

    if _names_only(value):
        return [item.strip() for item in value if item.strip()]
    return str_list(value)


def _related(fm: dict | None) -> dict[str, list[str]]:
    """``{"top": [...], "hermes": [...]}``: the names each related_skills key present lists."""
    return {key: _names(value) for key, value in _related_raw(fm).items()}


def related_names(text: str) -> list[str]:
    """Every name the SKILL.md's related_skills keys list (both places)."""
    from .frontmatter import split_frontmatter

    fm, _body = split_frontmatter(text, lenient=False)
    seen: list[str] = []
    for names in _related(fm).values():
        seen.extend(n for n in names if n not in seen)
    return seen


def _without_related(fm: dict) -> dict:
    out = {k: v for k, v in fm.items() if k != "related_skills"}
    metadata = out.get("metadata")
    if isinstance(metadata, dict) and isinstance(metadata.get("hermes"), dict):
        hermes = {k: v for k, v in metadata["hermes"].items() if k != "related_skills"}
        out["metadata"] = {**metadata, "hermes": hermes}
    return out


def _moved(names: list[str], old: set[str], new: str | None) -> list[str]:
    """``names`` with each one in ``old`` moved to ``new`` (dropped when ``new`` is None),
    never listing ``new`` twice. Every other entry stays as it is, where it is."""
    out: list[str] = []
    for name in names:
        if name.strip() in old:
            if new is None:
                continue
            name = new
        if name == new and name in out:
            continue
        out.append(name)
    return out


def _yaml_item(name: str) -> str:
    if _PLAIN_RE.match(name) and name not in _YAML_WORDS:
        return name
    return json.dumps(name, ensure_ascii=False)


def rewrite_related(text: str, old: set[str], new: str | None) -> str | None:
    """``text`` with every related_skills entry naming one of ``old`` moved to ``new``
    (an entry already naming ``new`` is not repeated; with ``new`` None the entries are
    dropped: the absorbing skill's own file never lists itself), or None when no
    related_skills key names ``old`` or the rewrite cannot be proved exact. Only a list
    of names (:func:`_names_only`) is rewritten, every entry kept as written however long
    the list; any other value that names ``old`` makes the answer None. Only the
    related_skills lines of the frontmatter change, and the result is parsed again: each
    list must be exactly the moved one as parsed (not as the loader's capped view reads
    it), no view of it may still name ``old``, and every other frontmatter key and the
    body must be unchanged."""
    from .frontmatter import split_frontmatter

    fm, body = split_frontmatter(text, lenient=False)
    if not isinstance(fm, dict):
        return None
    if not any(set(names) & old for names in _related(fm).values()):
        return None
    before = _related_raw(fm)
    bom = "﻿" if text.startswith("﻿") else ""
    lines = text.removeprefix(bom).split("\n")
    end = next((i for i in range(1, len(lines)) if lines[i].rstrip() == "---"), None)
    if end is None:
        return None
    out = list(lines)
    i = 1
    edits: list[tuple[int, int, list[str]]] = []
    while i < end:
        match = _KEY_RE.match(lines[i])
        if not match:
            i += 1
            continue
        indent, value = match.group(1), match.group(2).split(" #", 1)[0].strip()
        j = i + 1
        while j < end:
            line = lines[j]
            stripped = line.strip()
            lead = len(line) - len(line.lstrip())
            if stripped and lead <= len(indent) and not (lead == len(indent) and stripped.startswith("-")):
                break
            j += 1
        while j > i + 1 and not lines[j - 1].strip():
            j -= 1                     # trailing blank lines belong to no list
        region = "\n".join([value] + [ln.strip() for ln in lines[i + 1:j]])
        current = _parse_list(region)
        if current is None:
            return None
        if not _names_only(current):
            if set(_names(current)) & old:
                return None            # names old, but not as a list of names: not rewritten
            i = j
            continue
        moved = _moved(current, old, new) if set(_names(current)) & old else current
        if moved != current:
            if value and not value.startswith("["):
                return None            # a scalar list ("a, b"): not rewritten by hand
            if value or not moved:
                block = [f"{indent}related_skills: [{', '.join(_yaml_item(n) for n in moved)}]"]
            else:
                item = next((ln[: len(ln) - len(ln.lstrip())] for ln in lines[i + 1:j] if ln.strip()),
                            indent + "  ")
                block = [lines[i]] + [f"{item}- {_yaml_item(n)}" for n in moved]
            edits.append((i, j, block))
        i = j
    if not edits:
        return None
    for start, stop, block in reversed(edits):
        out[start:stop] = block
    result = bom + "\n".join(out)
    after_fm, after_body = split_frontmatter(result, lenient=False)
    if not isinstance(after_fm, dict) or after_body != body:
        return None
    # Exact on the values as parsed: a list the loader's view would cap or coerce must not
    # pass because both views agree (review-H330 r2).
    expected = {key: _moved(value, old, new) if _names_only(value) and set(_names(value)) & old else value
                for key, value in before.items()}
    after = _related_raw(after_fm)
    if after != expected or any(set(names) & old for names in _related(after_fm).values()):
        return None
    if _without_related(after_fm) != _without_related(fm):
        return None
    return result


def _parse_list(region: str) -> list | str | None:
    """A related_skills value (flow list, block list, scalar) as parsed; None when it is
    none of those."""
    import yaml

    try:
        data = yaml.safe_load(region if region.strip() else "[]")
    except Exception:
        return None
    if data is None:
        return []
    if isinstance(data, (list, str)):
        return data
    return None


# ── the holders outside the skills tree ──────────────────────────────────────────────

@dataclass
class Holders:
    """Where a skill can be named outside the skills tree. Each getter is read when a
    batch asks; one that fails is reported as unreadable, never as "nothing names it"."""

    jobs: Callable[[], list] = field(default=lambda: [])
    proposals: Callable[[], list[dict]] = field(default=lambda: [])
    batches: Callable[[], list[dict]] = field(default=lambda: [])
    bundles: Callable[[], list] | None = None
    switches: Callable[[], dict] | None = None
    load_set: Callable[[], dict] | None = None
    quick_commands: Callable[[], dict] | None = None
    #: H348: ``(job id, new action)`` saves a scheduled job's action by the owner's edit path
    #: (its checks and its re-registration). None: this holder's jobs are reported only.
    edit_job: Callable[[str, dict], Any] | None = None
    #: H348: job changes an agent suggested that wait for the owner (:class:`jobs_proposals.JobProposals`).
    job_proposals: Callable[[], list[dict]] = field(default=lambda: [])
    #: H348: every other text kept for a model, ``(texts, unread)`` (:func:`stored_text.read`).
    texts: Callable[[], tuple[list[dict], list[dict]]] = field(default=lambda: ([], []))

    def bundle_list(self) -> list:
        return self.bundle_snapshot()[0]

    def bundle_snapshot(self) -> tuple[list, list[dict]]:
        """``(bundles, skipped files)``: one read of the bundles folder, with every file
        :func:`bundles.snapshot` skipped (it did not parse, it was too large, a second file
        for one bundle) — a file that may name the skill and was not checked."""
        if self.bundles is not None:
            return list(self.bundles()), []
        from . import bundles

        loaded, skipped = bundles.snapshot()
        return list(loaded), list(skipped)

    def switch_state(self) -> dict:
        if self.switches is not None:
            return self.switches()
        from . import switches

        return switches.state()

    def load_lists(self) -> dict:
        if self.load_set is not None:
            return self.load_set()
        from agents.core import load_set

        return load_set.declared("skills")

    def quick_command_map(self) -> dict:
        """``{name: spec}`` as the owner stored it, a value the hub refuses to run included."""
        if self.quick_commands is not None:
            return self.quick_commands()
        from agents.core import settings_db

        value = settings_db.get_value("commands", "quick_commands", {})
        return value if isinstance(value, dict) else {}


def hub_holders(orch: Any = None) -> Holders:
    """The live hub's holders: its scheduled jobs, pending proposals and batches."""
    if orch is None:
        from agents.core.app_state import get_orch

        orch = get_orch()
    runner = getattr(orch, "jobs", None)
    job_store = getattr(runner, "store", None)
    proposals = getattr(orch, "skill_proposals", None)
    batches = getattr(orch, "skill_batches", None)
    edit = getattr(runner, "edit", None)
    from . import stored_text

    return Holders(
        texts=lambda: stored_text.read(orch),
        jobs=(lambda: list(job_store.list())) if job_store is not None else (lambda: []),
        job_proposals=(lambda: list(job_store.proposals.list())) if job_store is not None else (lambda: []),
        proposals=(lambda: list(proposals.list("pending"))) if proposals is not None else (lambda: []),
        batches=(lambda: list(batches.list("pending"))) if batches is not None else (lambda: []),
        edit_job=(lambda job_id, action: edit(job_id, action=action)) if callable(edit) else None,
    )


_JOB_FIELDS = ("prompt", "message", "title")


@dataclass(frozen=True)
class _Texts:
    """An action on its own, read as :func:`_job_texts` reads a job."""

    action: dict


def _job_texts(job: Any) -> list[tuple[str, str]]:
    action = getattr(job, "action", None) or {}
    out = []
    for key in _JOB_FIELDS:
        value = action.get(key)
        if isinstance(value, str) and value:
            out.append((key, value))
    payload = action.get("payload")
    if payload:
        with contextlib.suppress(TypeError, ValueError):
            out.append(("payload", json.dumps(payload, ensure_ascii=False)))
    return out


def _waiting_texts(record: dict) -> list[str]:
    """The text a pending skill proposal or batch would write; what it takes away is not in it."""
    ops = [op for op in record.get("operations") or [] if isinstance(op, dict)]
    return [value for value in [record.get("proposed"), *(op.get(key) for op in ops for key in
                                                         ("content", "new_string", "file_content"))]
            if isinstance(value, str) and value]


def _spoken(names: Iterable[str]) -> set[str]:
    """``names`` and the slug each is typed by after a ``/``."""
    from . import bundles

    names = {n for n in names if n}
    return names | {slug for slug in (bundles.slugify(n) for n in names) if slug}


#: A name with one of these in it is not an ordinary word standing beside "skill".
_DISTINCT_RE = re.compile(r"[-_.0-9]")


def rewrite_job_text(text: str, names: Iterable[str], new: str) -> str | None:
    """``text`` with every mention of the skill ``names`` moved to ``new``, or None when it
    has none or one of them does not say it means a skill.

    A job's text is a person's instruction, and a skill's name can be an ordinary word
    ("water the garden"), so a mention moves only where the text itself names a skill: the
    ``/name`` that opens it, ``skill_view(name)``, ``name skill``, and ``skill name`` when the
    name is quoted or could not be an ordinary word. One other mention leaves the whole text
    as it is: the caller reports it, and the skill stays."""
    from . import bundles

    names = _spoken(names)
    if not names or not text:
        return None
    slug = bundles.slugify(new)
    forms = _said_as_a_skill(names)
    distinct = [n for n in names if _DISTINCT_RE.search(n)]
    if distinct:
        forms.append(rf"(?<![A-Za-z0-9_])skill(?:-?[a-z]{{1,4}})?:?\s+(?P<n>{_any_of(distinct)}){_END}")
    spans: dict[tuple[int, int], str] = {}
    for form in forms:
        for match in re.finditer(form, text, re.IGNORECASE):
            spans[match.span("n")] = new
    if slug:
        opening = re.match(rf"\s*/(?P<n>{_any_of(names)})[-_]*(?=\s|$)", text, re.IGNORECASE)
        if opening:
            spans[opening.span("n")] = slug
    mentions = _mentions(text, names)
    placed = sorted(spans)
    if not mentions or not mentions <= set(spans) or any(b[0] < a[1] for a, b in zip(placed, placed[1:], strict=False)):
        return None
    out = text
    for (start, end), value in sorted(spans.items(), reverse=True):
        out = out[:start] + value + out[end:]
    return out


def job_pin(action: Any) -> str:
    """What a reviewer saw of one job: its whole action, as a digest."""
    return hashlib.sha256(json.dumps(action, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def job_plan(deleted: dict[str, tuple[Any, str | None]], holders: Holders,
             allowed: Container[str] | None = None) -> list[dict]:
    """The scheduled jobs whose text can be moved to the absorbing skill (H348), each with the
    texts before and after, its new action and its ``pin``. A job with a mention that cannot
    be moved, and one ``allowed`` does not hold, is left to :func:`outside`'s report."""
    from agents.core.autonomy.jobs import validate_action

    if holders.edit_job is None:
        return []
    moves = []
    for job in holders.jobs():
        if allowed is not None and str(getattr(job, "id", "")) not in allowed:
            continue
        action = dict(getattr(job, "action", None) or {})
        after, moved = dict(action), []
        for name, (skill, new) in deleted.items():
            ids = _spoken(identities(skill))
            named = [key for key, text in _job_texts(_Texts(after)) if mention_lines(text, ids)]
            if not named or not new:
                continue
            texts = {key: rewrite_job_text(after[key], identities(skill), new)
                     for key in named if key in _JOB_FIELDS}
            if len(texts) == len(named) and all(texts.values()):
                after.update(texts)
                moved.append(name)
        if moved and not validate_action(after, getattr(job, "options", None)):
            moves.append({"holder": "job", "id": str(job.id), "name": str(getattr(job, "name", "")),
                          "skills": moved, "pin": job_pin(action), "action": after, "was": action,
                          "changes": [{"field": key, "before": action[key], "after": after[key]}
                                      for key in _JOB_FIELDS if after.get(key) != action.get(key)]})
    return moves


def bundle_pin(members: Iterable[str]) -> str:
    """What a reviewer saw of one bundle: its member list, as a digest. A governed apply
    rewrites a bundle only while its members are still the ones the review showed."""
    return hashlib.sha256(json.dumps(list(members), ensure_ascii=False).encode("utf-8")).hexdigest()


def bundle_plan(deleted: dict[str, tuple[Any, str | None]], loaded: Iterable[Any], holders: Holders,
                allowed: Container[str] | None = None) -> tuple[list[dict], list[dict]]:
    """``(rewrites, left)`` for the bundles that list a deleted skill. ``deleted`` maps
    each deleted skill's name to ``(skill, absorbed_into)``. A bundle whose deleted
    members all have an absorbing skill is rewritten (``allowed``, when given, holds the
    bundle slugs that may be: the ones the owner saw); the rest are reported. Each
    rewrite carries its ``pin`` (:func:`bundle_pin` of the members before). A bundle file
    the folder read skipped is reported for every deleted skill, as unreadable: it was
    neither checked nor migrated (review-H330 r2)."""
    from . import bundles

    pool = list(loaded)
    by_path = {str(Path(skill.path)): name for name, (skill, _new) in deleted.items()}
    rewrites, left = [], []
    found, skipped = holders.bundle_snapshot()
    for problem in skipped:
        for name in deleted:
            left.append({"holder": "bundle", "skill": name, "file": str(problem.get("file") or ""),
                         "unreadable": True, "why": str(problem.get("reason") or "")})
    for bundle in found:
        hits: dict[str, str] = {}
        for member in bundle.skills:
            skill, _why = bundles.find_member(pool, member)
            if skill is not None and str(Path(skill.path)) in by_path:
                hits[member] = by_path[str(Path(skill.path))]
        if not hits:
            continue
        targets = {member: deleted[name][1] for member, name in hits.items()}
        if all(targets.values()) and (allowed is None or bundle.slug in allowed):
            members: list[str] = []
            for member in bundle.skills:
                name = targets.get(member) or member
                if name.casefold() not in {m.casefold() for m in members}:
                    members.append(name)
            rewrites.append({"holder": "bundle", "name": bundle.name, "slug": bundle.slug,
                             "skills": sorted(set(hits.values())), "before": list(bundle.skills),
                             "after": members, "pin": bundle_pin(bundle.skills), "bundle": bundle})
        else:
            for member, name in hits.items():
                left.append({"holder": "bundle", "name": bundle.name, "slug": bundle.slug, "skill": name,
                             "member": member,
                             "why": ("no absorbing skill named" if not targets[member] else
                                     "not in the batch the owner approved")})
    return rewrites, left


def _in_shared_tree(skill: Any) -> bool:
    from . import loader

    try:
        return Path(skill.path).resolve().is_relative_to(Path(loader.SKILLS_DIR).resolve())
    except OSError:
        return True


def outside(name: str, skill: Any, new: str | None, holders: Holders, *,
            exclude_batch: str | None = None, moved_jobs: Container[str] = (),
            stored: tuple[list[dict], list[dict]] | None = None) -> list[dict]:
    """Every holder outside the skills tree and the bundles that names ``skill`` (one
    deleted skill), each as a reported entry. ``moved_jobs`` are the jobs :func:`job_plan`
    moves off it; ``stored`` is :attr:`Holders.texts` when the caller read it already."""
    ids, words = identities(skill), command_words(skill)
    keys = {i.casefold() for i in ids}
    left: list[dict] = []
    try:
        jobs = holders.jobs()
    except Exception:
        logger.warning("skill references: the scheduled jobs could not be read", exc_info=True)
        left.append({"holder": "job", "unreadable": True})
        jobs = []
    spoken = _spoken(ids)
    for job in jobs:
        if str(getattr(job, "id", "")) in moved_jobs:
            continue
        for where, text in _job_texts(job):
            lines = mention_lines(text, spoken)
            if lines:
                left.append({"holder": "job", "id": str(getattr(job, "id", "")),
                             "name": str(getattr(job, "name", "")), "field": where, "lines": lines[:MAX_LINES]})
    try:
        waiting = [rec for rec in holders.job_proposals() if rec.get("operation") != "pause"]
    except Exception:
        logger.warning("skill references: the suggested jobs could not be read", exc_info=True)
        left.append({"holder": "job_proposal", "unreadable": True})
        waiting = []
    for rec in waiting:
        for where, text in _job_texts(_Texts(rec.get("action") or {})):
            lines = mention_lines(text, spoken)
            if lines:
                left.append({"holder": "job_proposal", "id": str(rec.get("id") or ""),
                             "name": str(rec.get("name") or ""), "field": where, "lines": lines[:MAX_LINES]})
    texts, unread = stored if stored is not None else holders.texts()
    if not _in_shared_tree(skill):
        # Another profile's hub loads only the shared skills folder, never this profile's own.
        texts, unread = ([row for row in rows if row["holder"] != OTHER_PROFILE] for rows in (texts, unread))
    for row in texts:
        lines = mention_lines(row["text"], spoken)
        if lines:
            left.append({**{k: v for k, v in row.items() if k != "text"}, "lines": lines[:MAX_LINES]})
        elif words and (row["holder"] in _TYPED or (
                row["holder"] == OTHER_PROFILE and _TYPED_ELSEWHERE.search(str(row.get("name") or "")))):
            word = _called(row["text"], words)
            if word:
                left.append({**{k: v for k, v in row.items() if k != "text"}, "command": word})
    left += [dict(row) for row in unread]
    try:
        commands = holders.quick_command_map()
    except Exception:
        logger.warning("skill references: the quick commands could not be read", exc_info=True)
        left.append({"holder": "quick_command", "unreadable": True})
        commands = {}
    for word, spec in sorted(commands.items(), key=lambda item: str(item[0])):
        spec = spec if isinstance(spec, dict) else {}
        for where, value in spec.items():
            # The slash itself is no part of the name: "/alpha" names alpha.
            if where != "type" and mention_lines(str(value or ""), spoken):
                left.append({"holder": "quick_command", "name": str(word), "field": where, "skill": name})
            elif where != "type" and (called := _called(str(value or ""), words)):
                left.append({"holder": "quick_command", "name": str(word), "field": where, "skill": name,
                             "command": called})
    try:
        lists = holders.load_lists()
    except Exception:
        logger.warning("skill references: the load set could not be read", exc_info=True)
        left.append({"holder": "load_set", "unreadable": True})
        lists = {}
    for key, setting in (("disabled", "skills_disabled"), ("only", "skills_only")):
        if ids & set(lists.get(key) or []):
            left.append({"holder": "load_set", "setting": f"loadset.{setting}", "skill": name})
    only = list(lists.get("only") or [])
    if new and only and new not in only:
        left.append({"holder": "load_set", "setting": "loadset.skills_only", "skill": name,
                     "warning": f"{new!r} is not in skills_only, so it does not load after a restart"})
    if new and new in set(lists.get("disabled") or []):
        left.append({"holder": "load_set", "setting": "loadset.skills_disabled", "skill": name,
                     "warning": f"{new!r} is in skills_disabled, so it does not load after a restart"})
    try:
        state = holders.switch_state()
    except Exception:
        state = {"__unavailable__": True}
    if state.get("__unavailable__"):
        left.append({"holder": "switch", "unreadable": True})
    else:
        if keys & {str(n).casefold() for n in state.get("disabled") or []}:
            left.append({"holder": "switch", "setting": "skills.disabled", "skill": name})
        for channel, names in sorted((state.get("channel_disabled") or {}).items()):
            if keys & {str(n).casefold() for n in names or []}:
                left.append({"holder": "switch", "setting": "skills.channel_disabled", "channel": channel,
                             "skill": name})
        for agent, names in sorted((state.get("agent_disabled") or {}).items()):
            if keys & {str(n).casefold() for n in names or []}:
                left.append({"holder": "switch", "setting": "skills.agent_disabled", "agent": agent, "skill": name})
    for getter, holder, key in ((holders.proposals, "proposal", "skill"), (holders.batches, "batch", "skills")):
        try:
            records = getter()
        except Exception:
            left.append({"holder": holder, "unreadable": True})
            continue
        for rec in records:
            if holder == "batch" and rec.get("id") == exclude_batch:
                continue
            named = rec.get(key)
            named = set(named) if isinstance(named, list) else {named}
            if holder == "batch":
                # A pending batch that names the skill as the one absorbing its delete cannot
                # apply once that skill is gone either (skill_batch_absorbed_unknown).
                named |= {op.get("absorbed_into") for op in rec.get("operations") or []
                          if isinstance(op, dict) and op.get("absorbed_into")}
            if keys & {str(n).casefold() for n in named if n}:
                left.append({"holder": holder, "id": str(rec.get("id") or ""), "skill": name})
            elif any(mention_lines(text, spoken) for text in _waiting_texts(rec)):
                left.append({"holder": holder, "id": str(rec.get("id") or ""), "skill": name, "field": "text"})
    return left


__all__ = [
    "Holders", "MAX_LEFT", "Named", "bundle_pin", "bundle_plan", "hub_holders", "identities", "job_pin", "job_plan",
    "OTHER_PROFILE", "mention_lines", "not_loaded", "outside", "read_skill", "related_names", "rewrite_job_text",
    "rewrite_related", "views",
]
