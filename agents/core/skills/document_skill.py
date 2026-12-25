"""H619 - a document of the owner's as a skill for the agents the owner names.

The text of the document goes into the skill whole, cut into files under ``references/`` at its
own headings; SKILL.md holds the steps, says which file holds what, and names the document and
its sha256. A model with a small context reads SKILL.md and opens one part, not the document.

No model writes any of it. The steps are the document's own numbered list, when it has one that
fits, or the ones the owner typed. A document is somebody's text, so nothing made from it is in
use before the owner has read it: :func:`propose` keeps the finished skill as an offer beside
the ones other hubs send (:mod:`.transfer`), and the owner approves its exact address there. The
offer shows every file, and a diff when a skill made from an earlier version is in use; that
version stays in use until the new one is approved.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import transfer
from .frontmatter import split_frontmatter
from .transfer import TransferRefused

MAX_DOCUMENT_BYTES = 8 * 1024 * 1024
#: About 150 pages. With the bounds below every part can be read by ``skill_view`` in one call and
#: the whole skill can be reviewed, shared and approved again.
MAX_TEXT_CHARS = 320_000
MAX_TEXT_BYTES = 900_000
PART_CHARS = 16_000
MAX_PARTS = 40
SMALL_PART_CHARS = 1_200
MAX_STEPS, MAX_STEP_CHARS = 40, 500
MAX_TITLE_CHARS, MAX_DESCRIPTION_CHARS = 80, 300
MAX_AGENTS = 16
READ_SECONDS = 60.0

_HEADING = re.compile(r"(#{1,6})[ \t]+(\S.*)")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_NUMBERED = re.compile(r"( {0,3})(\d{1,3})[.)][ \t]+(\S.*)")
_LIST_ENTRY = re.compile(r"(?:[-*+]|\d{1,3}[.)])[ \t]")
_VERSION = re.compile(r"(\d{1,6})\.(\d{1,6})\.\d{1,6}\Z")
_AGENT = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")

_CANNOT_READ = {
    "invalid_file": "its content is not what its name says, or it is damaged",
    "encrypted_pdf": "it needs a password",
    "too_many_pages": "it has too many pages",
    "no_text": "it has no text to read (a scan needs text recognition first)",
    "timeout": "reading it took too long",
    "too_much_text": "it holds too much text",
}


@dataclass(frozen=True)
class Document:
    name: str
    sha256: str
    text: str
    #: What of the document is not in ``text``, in words for the owner.
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Part:
    path: str
    title: str
    text: str


# -- reading ---------------------------------------------------------------------------------

def formats() -> list[str]:
    from agents.core.workspace.extract import ALLOWED_EXTENSIONS

    return list(ALLOWED_EXTENSIONS)


async def read_document(data: bytes, filename: str) -> Document:
    """The text of one file, or a refusal that says why there is none."""
    from agents.core.workspace import extract

    name = transfer.label(re.split(r"[\\/]", str(filename))[-1], 120)
    kind = extract.kind_for_filename(name)
    if kind is None:
        raise TransferRefused("unsupported_document", f"this kind of file cannot be read; use {', '.join(formats())}",
                              status=422)
    if not data:
        raise TransferRefused("empty_document", "the file is empty", status=422)
    if len(data) > MAX_DOCUMENT_BYTES:
        raise TransferRefused("document_too_large", f"the file is larger than {MAX_DOCUMENT_BYTES // 2**20} MB", status=422)
    if not extract.content_matches(kind, data):
        raise TransferRefused("invalid_file", f"{name} cannot be used: {_CANNOT_READ['invalid_file']}", status=422)
    notes: list[str] = []
    if kind in ("md", "txt"):
        text = await asyncio.to_thread(extract.decode_text, data)      # as it is written: its spacing can carry meaning
        if "\ufffd" in text:
            notes.append("some characters of the file could not be read; they show as \ufffd")
    else:
        try:
            found = await extract.extract_document(data, kind, timeout=READ_SECONDS)
        except extract.ExtractionError as exc:
            raise TransferRefused(exc.code, f"{name} cannot be used: {_CANNOT_READ.get(exc.code, 'it could not be read')}",
                                  status=422) from exc
        text = "\n\n".join(segment.text for segment in found.segments)
        if found.page_count and found.worded_pages < found.page_count:
            notes.append(f"{found.page_count - found.worded_pages} of its {found.page_count} pages have no text that "
                         "could be read, so the skill does not have them")
        if found.from_scan:
            notes.append("some pages are scans; their text was recognised and can hold mistakes")
        if kind != "csv":
            notes.append("pictures and layout are not in the skill, only text")
    text = await asyncio.to_thread(_plain, text)
    if not re.search(r"[^\W_]", text):
        raise TransferRefused("no_text", f"{name} cannot be used: {_CANNOT_READ['no_text']}", status=422)
    if len(text) > MAX_TEXT_CHARS or len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        raise TransferRefused("document_too_long", f"the document has {len(text):,} characters and a skill holds at most "
                              f"{MAX_TEXT_CHARS:,}; split it and make a skill from each part", status=422)
    return Document(name, hashlib.sha256(data).hexdigest(), text, notes)


def _plain(text: str) -> str:
    """Plain line ends, and none of the characters that a screen does not draw."""
    from ..security.quarantine import unseen_characters

    text = re.sub(r"\r\n?|[\u2028\u2029\x0b\x0c\x85]", "\n", text)
    return text.translate({ord(ch): None for ch in unseen_characters(text)}).strip("\n") + "\n"


# -- the parts -------------------------------------------------------------------------------

def _sections(text: str) -> list[tuple[list[str], str]]:
    """``text`` cut before its headings: ``(headings, text)`` pairs that join up to ``text``."""
    out: list[tuple[list[str], str]] = []
    lines: list[str] = []
    titles: list[str] = []
    fence = ""
    for line in text.splitlines(keepends=True):
        mark = _FENCE.match(line)
        heading = None if fence or mark else _HEADING.match(line)
        if mark:
            fence = "" if fence and mark[1].startswith(fence) else fence or mark[1]
        if heading:
            if lines:
                out.append((titles, "".join(lines)))
            lines, titles = [], [_title(heading[2].rstrip().rstrip("#"))]
        lines.append(line)
    return [*out, (titles, "".join(lines))]


def _title(text: str) -> str:
    return transfer.label(re.sub(r"[*_`]+", "", text), 80)


def _pieces(text: str) -> list[str]:
    """``text`` in pieces of at most :data:`PART_CHARS`, cut at a blank line, a line or a space."""
    out = []
    while len(text) > PART_CHARS:
        window = text[:PART_CHARS]
        cut = next((at + len(mark) for mark in ("\n\n", "\n", " ")
                    if (at := window.rfind(mark)) >= PART_CHARS // 2), PART_CHARS)
        out.append(text[:cut])
        text = text[cut:]
    return [*out, text]


def parts_of(text: str) -> list[Part]:
    """The document as files. Joined in order their text is ``text``, nothing added or left out."""
    rows: list[tuple[list[str], str]] = []
    for titles, section in _sections(text):
        pieces = _pieces(section)
        for number, piece in enumerate(pieces, 1):
            named = [f"{titles[0]} ({number} of {len(pieces)})"] if titles and len(pieces) > 1 else titles
            joined = len(rows[-1][1]) + len(piece) if rows else 0
            if rows and (joined <= SMALL_PART_CHARS or (joined <= PART_CHARS and not rows[-1][1].strip())):
                rows[-1] = (rows[-1][0] + named, rows[-1][1] + piece)
            else:
                rows.append((list(named), piece))
    while len(rows) > MAX_PARTS:         # MAX_TEXT_CHARS is small enough for a pair to fit one part
        at = min(range(len(rows) - 1), key=lambda i: len(rows[i][1]) + len(rows[i + 1][1]))
        rows[at:at + 2] = [(rows[at][0] + rows[at + 1][0], rows[at][1] + rows[at + 1][1])]
    out: list[Part] = []
    taken: set[str] = set()
    for number, (titles, body) in enumerate(rows, 1):
        shown = "; ".join(titles[:4]) + (f"; and {len(titles) - 4} more" if len(titles) > 4 else "")
        shown = shown or f"Part {number}: {_title(body)[:60]}"
        slug = base = _slug(titles[0] if titles else "", f"part-{number}", 40)
        count = 1
        while slug in taken:
            count += 1
            slug = f"{base}-{count}"
        taken.add(slug)
        out.append(Part(f"references/{slug}.md", shown, body))
    return out


def _slug(text: str, fallback: str, limit: int) -> str:
    """A file or folder name that every system takes."""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")[:limit].strip("-")
    if not slug:
        return fallback
    return f"{slug}-skill" if transfer._WINDOWS_NAMES.match(slug) else slug


# -- the draft -------------------------------------------------------------------------------

def _numbered_steps(text: str) -> list[str]:
    """The document's first numbered list with two entries or more, when all of it fits as steps.

    A list that holds code, or that goes on after something else came between, is not offered at
    all: some of its entries would read as the whole procedure."""
    fence = ""
    found: list[str] = []
    indent, inside, ended = 0, 0, False                  # where an entry begins, and its words
    for line in text.splitlines():
        mark = _FENCE.match(line)
        code = bool(fence or mark)
        if mark:
            fence = "" if fence and mark[1].startswith(fence) else fence or mark[1]
        if not line.strip():
            continue
        entry = None if code else _NUMBERED.match(line)
        if found and not ended:
            words = line.lstrip()
            deep = len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())
            if deep > indent:
                if code or words[:3] in ("```", "~~~") or (deep >= inside + 4 and not _LIST_ENTRY.match(words)):
                    return []
                found[-1] += " " + words.rstrip()        # an entry that goes on, or a list inside it
                continue
            if entry and int(entry[2]) == len(found) + 1:
                found.append(entry[3].strip())
                indent, inside = len(entry[1]), entry.start(3)
                continue
            ended = True
        if entry and int(entry[2]) == 1:
            if len(found) >= 2:
                break
            found, indent, inside, ended = [entry[3].strip()], len(entry[1]), entry.start(3), False
        elif entry and found and int(entry[2]) > len(found):
            return []
    fits = 2 <= len(found) <= MAX_STEPS and all(len(step) <= MAX_STEP_CHARS for step in found)
    return found if fits else []


def draft(document: Document) -> dict[str, Any]:
    """The title, the description and the steps the document itself offers."""
    heading = next((titles[0] for titles, _ in _sections(document.text) if titles), "")
    title = (heading or transfer.label(Path(document.name).stem.replace("_", " ").replace("-", " ")) or "Document")
    title = title[:MAX_TITLE_CHARS].strip()
    steps = _numbered_steps(document.text)
    return {"title": title, "description": f"Use when a task needs what \"{title}\" says.",
            "steps": steps, "steps_from": "document" if steps else "none"}


def _line(value: object, what: str, limit: int) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if (not text or len(text) > limit or len(text.splitlines()) != 1
            or any(unicodedata.category(ch)[0] == "C" for ch in text)):
        raise TransferRefused("bad_" + what, f"the {what} is one line of 1 to {limit} characters", status=422)
    return text


def build(document: Document, *, agents: list[str], title: str, description: str, steps: list[str],
          version: str) -> transfer.Package:
    """The skill: its folder, and its files as they would be installed."""
    import yaml

    title = _line(title, "title", MAX_TITLE_CHARS)
    description = _line(description, "description", MAX_DESCRIPTION_CHARS)
    if len(steps) > MAX_STEPS:
        raise TransferRefused("bad_step", f"a skill has at most {MAX_STEPS} steps", status=422)
    steps = [_line(step, "step", MAX_STEP_CHARS) for step in steps]
    if not agents or len(agents) > MAX_AGENTS or any(not _AGENT.match(agent) or agent == "all" for agent in agents):
        raise TransferRefused("bad_agents", "name the agents the skill is for", status=422)
    folder = _slug(title, "", 60)
    if not folder:
        raise TransferRefused("bad_title", "the title needs a few Latin letters or digits: the skill's folder is named "
                                           "after it", status=422)
    parts = parts_of(document.text)
    head = {"name": folder, "description": description, "version": version, "agents": list(dict.fromkeys(agents)),
            "metadata": {"nerva": {"source_document": {"name": document.name, "sha256": document.sha256}}}}
    rows = steps or ["Find the part below that answers the task and open it with skill_view.",
                     "Do what it says. Say so when the document has no answer."]
    body = "\n".join([
        "---", yaml.safe_dump(head, sort_keys=False, allow_unicode=True, width=1000).rstrip("\n"), "---",
        f"## {title}", "", "## Steps", "", *(f"{number}. {step}" for number, step in enumerate(rows, 1)), "",
        "## The document", "",
        f"These files hold the whole text of {document.name}. Open the one you need with skill_view before you rely "
        "on what it says.", "", *(f"- `{part.path}`: {part.title}" for part in parts), ""])
    files = {"SKILL.md": body.encode("utf-8"), **{part.path: part.text.encode("utf-8") for part in parts}}
    return transfer.Package(folder, files, transfer.address_of(files))


def source_of(skill_md: bytes | None) -> dict[str, str]:
    """``{"name", "sha256"}`` of the document a skill says it was made from, else ``{}``."""
    try:
        head = split_frontmatter((skill_md or b"").decode("utf-8"))[0] or {}
        found = head["metadata"]["nerva"]["source_document"]
        if re.fullmatch(r"[0-9a-f]{64}", found["sha256"]):
            return {"name": transfer.label(found["name"], 120), "sha256": found["sha256"]}
    except (UnicodeError, KeyError, TypeError):
        pass
    return {}


# -- the offers ------------------------------------------------------------------------------

def inbox() -> transfer.SkillInbox:
    from agents.core.paths import data_path

    return transfer.SkillInbox(Path(data_path("skill_documents.sqlite3")))


def skills_dir() -> Path:
    from .loader import _writable_skills_dir

    return _writable_skills_dir()


def _installed(folder: str) -> tuple[Path, str | None, dict[str, bytes]]:
    """The folder a skill from a document takes. One that holds another skill is not touched."""
    target, fingerprint, files = transfer._local(skills_dir(), folder)
    if fingerprint is not None and not source_of(files.get("SKILL.md")):
        raise TransferRefused("title_taken", f"the skill in the folder {folder} was not made from a document; give this "
                                             "one another title")
    return target, fingerprint, transfer._content(files)[0]


def _next_version(skill_md: bytes) -> str:
    version = str((split_frontmatter(skill_md.decode("utf-8", "replace"))[0] or {}).get("version") or "")
    found = _VERSION.match(version)
    return f"{found[1]}.{int(found[2]) + 1}.0" if found else "1.0.0"


def propose(document: Document, *, agents: list[str], title: str | None, description: str | None,
            steps: list[str] | None, loader) -> dict[str, Any]:
    """Make the skill and keep it as an offer. Nothing is installed or changed."""
    from ..security.quarantine import detect_injection_normalized

    own = draft(document)
    chosen = {"title": title if title is not None else own["title"],
              "description": description if description is not None else own["description"],
              "steps": steps if steps is not None else own["steps"]}
    folder = _slug(chosen["title"], "", 60) if isinstance(chosen["title"], str) else ""
    local, version = None, "1.0.0"
    if folder:
        _target, local, files = _installed(folder)
        if local is not None:
            version = str((split_frontmatter(files["SKILL.md"].decode("utf-8", "replace"))[0] or {}).get("version")
                          or "1.0.0")
    package = build(document, agents=agents, version=version, **chosen)
    if local is not None and package.address != transfer.address_of(files):
        package = build(document, agents=agents, version=_next_version(files["SKILL.md"]), **chosen)
    held = next(filter(None, (transfer._credential_at(name, package.files[name]) for name in sorted(package.files))), "")
    if held:
        raise TransferRefused("holds_credential", f"{held} of the skill would hold something that looks like a key or a "
                              "password; take it out of the document, or write a placeholder such as <your key>", status=422)
    if detect_injection_normalized(package.files["SKILL.md"].decode("utf-8")):
        raise TransferRefused("injection", "the title, the description, a step or a heading tries to give the model orders "
                                           "that a skill may not give", status=422)
    transfer._check_paths(package.files)
    package = transfer.Package(package.folder, package.files, package.address, provenance={
        "document": document.name, "document_sha256": document.sha256, "document_notes": ". ".join(document.notes)})
    box = inbox()
    status = box.receive(package, tier=transfer.DOCUMENT_TIER, source=transfer.DOCUMENT_TIER, source_label=document.name,
                         installed=None if local is None else transfer.address_of(files), asked=True)
    said = {"document": {"name": document.name, "sha256": document.sha256, "notes": document.notes}, **chosen,
            "steps_from": "you" if steps is not None else own["steps_from"], "status": status}
    if status == "already_here":
        waits = (skills_dir() / folder / "PENDING_REVIEW").exists()
        return {**said, "folder": folder, "address": package.address, "in_use": not waits,
                "message": "this skill is installed but withdrawn: approve it again in Pending Skills" if waits
                else "this skill is installed already and nothing in it would change"}
    row = next(row for row in box.rows() if row["address"] == package.address and row["folder"] == folder
               and row["state"] == "pending")
    return {**said, **review(row["id"], loader)}


def review(offer_id: str, loader) -> dict[str, Any]:
    """The whole skill as an approval would install it, with a diff against the one in use."""
    out = transfer.review(inbox(), offer_id, skills_dir(), loader)
    _target, local, before = _installed(out["folder"])
    after = {row["path"]: row["text"] or "" for row in out["files"]}
    diffs = []
    if local is not None:
        for name in sorted(set(before) | set(after), key=lambda n: (n != "SKILL.md", n)):
            old = before.get(name, b"").decode("utf-8", "replace")
            new = after.get(name, "")
            if old != new:
                diffs.append({"path": name, "diff": "".join(
                    line if line.endswith("\n") else line + "\n" for line in difflib.unified_diff(
                        old.splitlines(keepends=True), new.splitlines(keepends=True), f"now/{name}", f"then/{name}"))})
    return {**out, "diffs": diffs}


def approve(offer_id: str, address: str, *, replace: str, loader) -> dict[str, Any]:
    """Install exactly the skill the owner read and switch it on."""
    box = inbox()
    _installed(box.get(offer_id)["folder"])
    return transfer.approve(box, offer_id, address, skills_dir=skills_dir(), loader=loader, replace=replace)


def reject(offer_id: str, address: str) -> dict[str, Any]:
    inbox().decide(offer_id, address, "rejected")
    return {"ok": True, "decision": "reject", "id": offer_id}


def overview(loader) -> dict[str, Any]:
    """What waits for the owner, and the skills made from documents that are here."""
    from .loader import _small_file, loader_name

    rows = []
    try:
        folders = sorted(path for path in skills_dir().iterdir() if path.is_dir() and not path.name.startswith("."))
    except OSError:
        folders = []
    for folder in folders:
        text = _small_file(folder / "SKILL.md")
        source = source_of(text)
        if not source:
            continue
        head = split_frontmatter(text.decode("utf-8", "replace"))[0] or {}
        skill = loader.skills.get(loader_name(folder) or folder.name)
        shared = transfer.shared_by(folder)
        rows.append({"folder": folder.name, "document": source, "agents": [str(a) for a in head.get("agents") or []],
                     "version": str(head.get("version") or ""),
                     "in_use": bool(skill is not None and not skill.sandboxed and not (folder / "PENDING_REVIEW").exists()),
                     "came_from": shared.get("device", "") if shared else ""})
    return {"waiting": [transfer.public(row) for row in inbox().rows() if row["state"] == "pending"], "skills": rows,
            "formats": formats(), "limits": {"bytes": MAX_DOCUMENT_BYTES, "characters": MAX_TEXT_CHARS,
                                             "steps": MAX_STEPS}}


def withdraw(folder: str, *, loader, tell: Callable[..., bool] | None = None) -> dict[str, Any]:
    """Take a document skill out of use for every agent and conversation, and tell the other hubs."""
    if not transfer.FOLDER.match(folder):
        raise TransferRefused("not_installed", "no skill has that folder name", status=404)
    target, fingerprint, files = _any_state(folder)
    if fingerprint is None or not source_of(files.get("SKILL.md")):
        raise TransferRefused("not_installed", f"no skill made from a document is in the folder {folder}", status=404)
    out = transfer.withdraw(target, loader=loader)
    return {**out, "other_hubs": bool(tell and tell(folder, again=not out["already"]))}


def _any_state(folder: str) -> tuple[Path, str | None, dict[str, bytes]]:
    """As :func:`transfer._local`, but a folder that cannot be read whole can still be withdrawn."""
    from .loader import _small_file

    try:
        return transfer._local(skills_dir(), folder)
    except TransferRefused:
        target = skills_dir() / folder
        return target, "", {"SKILL.md": _small_file(target / "SKILL.md") or b""}


__all__ = ["Document", "approve", "build", "draft", "formats", "inbox", "overview", "parts_of", "propose", "read_document",
           "reject", "review", "source_of", "withdraw"]
