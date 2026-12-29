"""Move in from another assistant: read the plan, choose, approve again, undo (H642).

The desktop's page for what ``nerva import`` does on the command line. It reads the installs of
Hermes, OpenClaw, Claude Code and Codex in the home folder of the account the hub runs as, and
nothing else: no path comes from the browser.

* :func:`build` is the plan. One line for everything found, with what would come over, what stays
  behind and why. It writes nothing and shows no value of a key.
* :func:`apply` brings over the chosen lines of exactly the plan that was read. A plan that says
  something else by now is refused. Nothing it brings over is trusted: a skill waits for its
  review, a memory line for the memory review, an MCP server is not connected, a schedule is
  paused, and a standing permission is a card in the decision inbox that grants nothing.
* :func:`undo` takes one import back: what is still as it was brought over goes, with the approval
  it got since. What the owner changed stays, and the answer says so.

Each import keeps a record in ``<data>/imports/runs``. A line of it is written before the thing
itself, so an import that was cut short can be taken back too. It holds names and digests, no
text of a memory and no value.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.core.paths import data_path

logger = logging.getLogger("jarvis.migration")

SECTIONS = ("skills", "persona", "memory", "mcp", "permissions", "schedules", "tokens")
LABELS = {"hermes": "Hermes", "openclaw": "OpenClaw", "claude-code": "Claude Code", "codex": "Codex"}
NEW, CHANGED, SAME, CONFLICT, STAYS = "new", "changed", "unchanged", "conflict", "left_out"
SELECTABLE = (NEW, CHANGED)
#: Cards for the decision inbox that one import may file.
MAX_CARDS = 50
#: Where an imported command rule holds: the agent that chats with the owner, on this computer.
RULE_AGENT, RULE_TARGET = "jarvis", "local-host"
_SHOWN = 2000
_RUN_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}")
_RUNS_SHOWN = 20
#: How far back in the audit log an undo looks for a server that was removed.
_AUDIT_READ = 5000
#: Plans are told apart with a key of this process, so the digest a page holds says nothing about
#: the values it covers. After a restart the plan is read again.
_PLAN_KEY = secrets.token_bytes(32)
_DEFINITION = ("transport", "command", "url", "cwd", "secret_env", "auth", "oauth")
#: What Nerva itself writes into an imported skill's folder.
_SKILL_FILES = frozenset({"SKILL.md", "manifest.json", "PENDING_REVIEW", "SKILL.sig", "OWNER_APPROVED_IN_PROCESS"})
_CHANGED_SINCE = "it was changed since, by you or by a later import, so it stays"
_LATER = "it was removed since, and a later import brought it over again; undo that one first"
_YOURS_SINCE = "you removed it and added it again yourself since, so it stays"

#: What happens after a line is brought over, in the words of the plan.
NEXT = {
    "skills": "Waits for your review in Pending skills. It runs nothing until you approve it.",
    "persona": "Becomes a preview file. No agent reads it; you take from it what you want.",
    "memory": "Waits for you in Long-term memory. It is not remembered until you approve it.",
    "mcp": "Is saved and not connected, with none of its tools. You approve it in MCP servers.",
    "permissions": "Becomes a card in the Decision inbox. The command keeps asking until you approve it.",
    "schedules": "Is saved paused and delivers nowhere. You read it and resume it in Jobs.",
    "tokens": "Is copied into the encrypted store under this name. A provider's key there can switch that provider on.",
}
_SKILL_WORDS = {
    "exists": "Nerva has another skill of this name; it was not changed",
    "source_moved": "its folder moved there",
    "source_removed": "it is gone from there; the skill here stays",
    "source_renamed": "it has another name there now; the skill here stays",
    "source_unreadable": "it cannot be read there now; the skill here stays",
    "source_untrusted": "its record names a file outside that installation; the skill here stays",
    "invalid_skill_md": "its SKILL.md is not a valid skill",
    "unsafe_skill_name": "its name is not one Nerva can use",
    "source_changed_since_authorized": "it changed while it was brought over; read the plan again",
    "skill_linked": "it is a link, and a link is not followed",
    "skill_too_large": "its SKILL.md is too large to read",
    "skill_unreadable": "it cannot be read",
    "skill_md_unreadable": "its SKILL.md cannot be read as text",
    "skill_too_many": "it holds more skills than are read from one folder; the rest stays there",
}


def skill_reason(code: str) -> str:
    """Why a skill is not brought over, in the words of the plan."""
    return _SKILL_WORDS.get(code, code.replace("_", " "))


class Refused(Exception):
    """Why nothing was changed: a code, and one sentence for a person."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _sha(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()


# ── the plan ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Item:
    """One line of the plan."""

    section: str
    source: str
    key: str                               # the same for the same thing in every plan
    name: str
    status: str
    reason: str = ""
    details: tuple[str, ...] = ()
    left_behind: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()            # what its text looks like to the injection scan
    content: Any = field(default="", repr=False)    # what the plan's digest covers and no page is told
    payload: Any = field(default=None, repr=False, compare=False)

    @property
    def id(self) -> str:
        return _sha(self.section, self.source, self.key)[:24]

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "section": self.section, "source": self.source, "name": self.name,
                "status": self.status, "selectable": self.status in SELECTABLE, "reason": self.reason,
                "details": list(self.details), "left_behind": list(self.left_behind), "flags": list(self.flags)}


@dataclass(frozen=True)
class Plan:
    home: str
    sources: tuple[dict, ...]
    items: tuple[Item, ...]
    not_read: tuple[dict, ...] = ()

    @property
    def digest(self) -> str:
        said = json.dumps([[item.public(), item.content] for item in self.items], sort_keys=True, default=str)
        return hmac.new(_PLAN_KEY, said.encode("utf-8"), hashlib.sha256).hexdigest()

    def public(self) -> dict[str, Any]:
        return {"plan": self.digest, "home": self.home, "sources": list(self.sources),
                "not_read": list(self.not_read), "sections": [{"id": name, "next": NEXT[name]} for name in SECTIONS],
                "items": [item.public() for item in self.items], "max_cards": MAX_CARDS}


@dataclass
class Hub:
    """The running hub, as far as an import touches it. The router fills it in."""

    orch: Any
    mcp_rows: Callable[[], list[dict]]             # every server it knows, connected or not
    mcp_refusal: Callable[[], Awaitable[str]]      # why its server list may not change now, or ""
    mcp_add: Callable[[dict], Awaitable[str]]      # why not, or ""
    mcp_remove: Callable[[str], Awaitable[str]]    # why not, or ""
    rediscover: Callable[[], Awaitable[None]]      # the skills folder changed
    audit: Callable[[str, str, dict], None]
    busy: bool = False

    @property
    def rules(self) -> Any:
        return getattr(getattr(self.orch, "autonomy", None), "command_rules", None)

    @property
    def jobs(self) -> Any:
        return getattr(self.orch, "jobs", None)

    @property
    def skills_dir(self) -> Path:
        return Path(self.orch.skill_importer.skills_dir)


def _root() -> Path:
    return data_path()


def _imports_db() -> Path:
    return data_path("imports", "imports.db")


def _secrets_file() -> Path:
    return data_path("security", "secrets.enc")     # the one the hub reads


def sources() -> dict[str, Any]:
    """Which assistants are installed here, without reading what is in them."""
    from agents.core.skills.importer import detect_sources

    return {"home": str(Path.home()), "sources": [_source(found) for found in detect_sources()],
            "not_read": _not_read()}


def _not_read() -> list[dict[str, str]]:
    """The installs that are here and are not read, because their folder is a link, and what to do."""
    from agents.core.skills.importer import linked_reason, linked_sources

    return [{"id": source, "label": LABELS[source], "root": str(root), "reason": linked_reason(root, target)}
            for source, root, target in linked_sources()]


def _source(found: Any) -> dict[str, str]:
    return {"id": found.source, "label": LABELS[found.source], "root": str(found.root)}


def build(hub: Hub) -> Plan:
    """The plan as things are now. Blocking; writes nothing."""
    from agents.core.skills.importer import detect_sources

    found = detect_sources()
    items: list[Item] = []
    readers = [_Reader(hub, source, items) for source in found]
    for reader in readers:                 # the key of one may stand in a file of another
        for other in readers:
            reader.keys.also(other.keys)
    for reader in readers:
        items += reader.read()
    order = {name: place for place, name in enumerate(SECTIONS)}
    items.sort(key=lambda item: order[item.section])
    return Plan(str(Path.home()), tuple(_source(source) for source in found), tuple(items),
                tuple(_not_read()))


class _Reader:
    """The lines of one installation. *before* holds the lines of the ones read earlier."""

    def __init__(self, hub: Hub, source: Any, before: list[Item]) -> None:
        from scripts import import_inactive, import_sources, nerva_import

        self.hub, self.source, self.before = hub, source, before
        self.inactive, self.files, self.importer = import_inactive, import_sources, nerva_import
        self.config, self.servers, self.unreadable = {}, [], ""
        try:
            self.config, self.servers = import_sources.servers_of(source)
        except ValueError as exc:
            self.unreadable = str(exc)
            if source.source == import_inactive.SOURCE:      # its schedules can still be read
                with contextlib.suppress(ValueError):
                    self.config = import_inactive._config(source.root)
        self.keys = import_inactive.known_keys(source, self.config, self.servers)

    def read(self) -> list[Item]:
        out: list[Item] = []
        seen = {item.id for item in self.before}
        for name in SECTIONS:
            try:
                found = list(getattr(self, f"_{name}")())
            except Exception:
                logger.warning("the %s of %s could not be read for the plan", name, self.source.source, exc_info=True)
                found = [self._item(name, "unread", LABELS[self.source.source], STAYS, "it could not be read")]
            for item in found:
                while item.id in seen:                       # two of one name: each is its own line
                    item = replace(item, key=item.key + "+")
                seen.add(item.id)
                out.append(item)
        return out

    def _item(self, section: str, key: str, name: str, status: str, reason: str = "", **more: Any) -> Item:
        return Item(section, self.source.source, key, name, status, reason, **more)

    def _said(self, text: Any, otherwise: str, limit: int = _SHOWN) -> str:
        return self.keys.label(text, limit) or otherwise

    def _file(self, path: str) -> str:
        return self._said(path, "a file whose name looks like it holds a key")

    def _holds_key(self, command: str) -> bool:
        """Also when a shell's quotes stand inside the key."""
        return self.keys.in_text(command) or self.keys.in_text(self.files.words_of(command))

    def runner(self) -> Any:
        from scripts.nerva_import import ImportRunner

        return ImportRunner(self.source, skills_dir=self.hub.skills_dir, update_skills=True,
                            skill_backup_dir=data_path("imports", "skill_backups"),
                            approval_revoker=self.importer._approval_revoker(),
                            sections=("skills", "memory"))

    def _skills(self) -> Iterator[Item]:
        runner = self.runner()
        rows = asyncio.run(runner._skills(True))
        for place, row in enumerate(rows):
            folder = self.source.skill_dirs[place] if place < len(self.source.skill_dirs) else None
            name = self._said(row.get("slug") or Path(row.get("source_dir") or "").name, "a skill without a name")
            why, state = str(row.get("reason") or ""), row["status"]
            reason = skill_reason(why)
            status = {"would_import": NEW, "changed": CHANGED, "skipped": CONFLICT, "rejected": STAYS}.get(state, SAME)
            if why == "exists" and not (self.hub.skills_dir / name).exists():
                reason = "another skill of this name is listed above"
            details = [self._said(f"Folder {row['source_dir']}", "A folder whose name looks like a key")] if row.get(
                "source_dir") else []
            if status == CHANGED:
                diff = row.get("diff") or {}
                reason = "it changed there since it was imported"
                if row.get("local_modified"):
                    details.append("You edited the copy here. It is replaced; a copy of it is kept.")
                details += [self._said(line, "a line that looks like it holds a key", 200) for line in diff.get("preview") or []]
                if diff.get("truncated"):
                    details.append("More lines changed than are shown here.")
            elif status == SAME:
                reason = _SKILL_WORDS.get(state, "it was imported before")
            if status in SELECTABLE and self.keys.in_text(str(row.get("slug") or "")):    # the record would keep it
                status, reason = STAYS, HOLDS_KEY
            yield self._item("skills", f"{row.get('source_dir') or ''}:{row.get('slug') or place}", name, status, reason,
                             details=tuple(details), flags=_flags(row.get("injection_flags")),
                             left_behind=tuple(self._said(name, "a file") for name in other_files(folder)),
                             content=[row.get("sha256"), row.get("old_sha256"), state],
                             payload=(self, folder, row))

    def _persona(self) -> Iterator[Item]:
        preview = self.importer.build_persona_preview(self.source)
        if preview is None:
            return
        target = _persona_file(self.source.source)
        there, text = _bytes(target), preview.render().encode("utf-8")
        status = NEW if there is None else SAME if there == text else CHANGED
        yield self._item("persona", "preview", ", ".join(Path(name).name for name in preview.files), status,
                         {SAME: "the preview file is there already", CHANGED: "the preview file here is an older one"}.get(status, ""),
                         details=(f"{len(preview.text)} characters",), flags=_flags(preview.injection_flags),
                         content=preview.sha256, payload=(target, text))

    def _memory(self) -> Iterator[Item]:
        from agents.core.automation_contracts import contract_denial
        from agents.core.learning.imported_memory import (
            APPROVED,
            KG_WRITE_KIND,
            PENDING,
            REJECTED,
            ImportedMemoryView,
        )

        runner, known = self.runner(), ImportedMemoryView(_imports_db())
        words = {PENDING: "it waits for you in Long-term memory", APPROVED: "you approved it before",
                 REJECTED: "you declined it before"}
        for fact in runner.memory_facts():
            denial = contract_denial(self.importer.MEMORY_IMPORT_CONTRACT.evaluate(
                {"kind": KG_WRITE_KIND, **fact.kernel_payload()}))
            there = known.status(fact.fingerprint)
            status = STAYS if denial else SAME if there else NEW
            reason = self.importer.memory_reason(denial) if denial else words.get(there or "", "")
            if status == NEW and self.keys.in_text(fact.line):       # the owner could not read what he ticks
                status, reason = STAYS, HOLDS_KEY
            yield self._item("memory", fact.fingerprint,
                             self._said(fact.line, "a line that looks like it holds a key, so it is not shown"), status, reason,
                             details=tuple(map(self._file, fact.origin_file.split("\n"))), flags=_flags(fact.injection_flags),
                             content=fact.fingerprint, payload=(runner, fact))
        for left in runner.memory_left_out:
            where = self.importer.lines_said(left)
            yield self._item("memory", f"left:{left['file']}:{left['line'] or ''}",
                             self._file(Path(left["file"]).name) + (f", {where}" if where else ""), STAYS,
                             self.importer.memory_reason(left["reason"]), details=(self._file(left["file"]),))

    def _mcp(self) -> Iterator[Item]:
        from agents.core.mcp.catalog import staging

        if self.unreadable:
            yield self._item("mcp", "unread", self.inactive.SERVER_FILES[self.source.source], STAYS, self.unreadable)
            return
        above = {item.name for item in self.before if item.section == "mcp" and item.payload}
        lines = self.inactive.ServerImport(_root(), write=None).classify(
            self.hub.mcp_rows(), self.servers, self.keys, self.source.source)
        for place, (line, row) in enumerate(lines):
            status = {"would_import": NEW, "already_there": SAME, "conflict": CONFLICT}.get(line["status"], STAYS)
            reason, details = line["reason"] or ("Nerva has this server already" if status == SAME else ""), []
            if row is not None:
                row = _saved_server(row)
                details = [_exact(f"Runs {row['command']}" if row.get("command") else f"Connects to {row.get('url')}")]
                details += [_exact(f"In the folder {row['cwd']}")] if row.get("cwd") else []
                details += [f"Needs a value for {name}" for name in row.get("secret_env") or []]
                details += [LISTED_ABOVE] if row["name"] in above else []
                if staging(row["name"]) is not None:
                    status, reason, row = CONFLICT, "a server of this name is being checked now", None
            yield self._item("mcp", f"{line['name']}:{place}", line["name"], status, reason, details=tuple(details),
                             left_behind=tuple(line["not_carried_over"]), content=row, payload=row)

    def _permissions(self) -> Iterator[Item]:
        from agents.core.autonomy.command_rules import CommandRuleRefused
        from agents.core.permission_ledger import terms_key

        try:
            found = self.files.rules_of(self.source)
        except ValueError as exc:
            yield self._item("permissions", "unread", LABELS[self.source.source], STAYS, str(exc))
            return
        label, rules = LABELS[self.source.source], self.hub.rules
        words = {"active": "it is in force already", "waiting": "its card waits in the Decision inbox",
                 "declined": "you declined it before; you can still ask for it in Permissions"}
        standings = rules.standings() if rules is not None and any(rule.pattern for rule in found) else {}
        asked = {item.content for item in self.before if item.section == "permissions" and item.payload}
        for rule in found[:self.files.MAX_RULES]:
            hidden = "a rule that looks like it holds a key, so it is not shown"
            name = self._said(rule.text, hidden, 400)
            reason = "" if not rule.reason else "another rule there stops some of its commands" if self._holds_key(
                rule.reason) else self._said(rule.reason, "")
            folder = (f"Only in {self._said(rule.folder, 'a folder')}",) if rule.folder else ()
            item = self._item("permissions", _sha(rule.effect, rule.text, rule.folder), name, STAYS, reason, details=folder)
            if any(map(self._holds_key, (rule.text, rule.folder, rule.pattern))):     # a card would show it
                yield replace(item, name=hidden, reason=HOLDS_KEY)
                continue
            if reason or not rule.pattern:
                yield replace(item, reason=reason or "Nerva has no permission that means the same")
                continue
            try:
                if rules is None:
                    raise CommandRuleRefused("unavailable")
                terms = rules.terms(rule.pattern, RULE_TARGET, RULE_AGENT, rule.folder or None, label)
                key = terms_key(terms)
            except CommandRuleRefused as exc:
                yield replace(item, reason=TERMINAL_OFF if exc.reason == "target_unavailable" else str(exc))
                continue
            item = replace(item, details=(f"Asks for: {rules.title(terms, label)}",), content=key)
            if key in standings:
                yield replace(item, status=SAME, reason=words[standings[key][0]])
            elif key in asked:
                yield replace(item, status=CONFLICT, reason="the same rule is listed above")
            else:
                asked.add(key)
                yield replace(item, status=NEW, reason="", payload=(terms, label))
        if len(found) > self.files.MAX_RULES:
            yield self._item("permissions", "more", f"{len(found) - self.files.MAX_RULES} more rules", STAYS,
                             f"only the first {self.files.MAX_RULES} are read")

    def _schedules(self) -> Iterator[Item]:
        if self.source.source != self.inactive.SOURCE:
            return
        try:
            jobs = self.inactive._jobs(self.source.root)
        except ValueError as exc:
            yield self._item("schedules", "unread", "cron/jobs.json", STAYS, str(exc))
            return
        zone, theirs = self.inactive._zone(True), self.config.get("timezone")
        records, seen = self.inactive._JobRecords(data_path("autonomy", "jobs.db")), set()
        for place, job in enumerate(jobs, start=1):
            name = self._said(job.get("name") if isinstance(job, dict) else "", f"job {place}", 80)
            try:
                if self.hub.jobs is None:
                    raise self.inactive._Stays("Nerva's jobs are not available on this hub")
                if place > self.inactive.MAX_ITEMS:
                    raise self.inactive._Stays(f"only the first {self.inactive.MAX_ITEMS} are read")
                fields, dropped, delivered = self.inactive.job_fields(
                    job, self.keys, zone=zone, their_zone=theirs if isinstance(theirs, str) else "")
                key = self.inactive._identity(job)
                if key in seen:
                    raise self.inactive._Stays("another job in the file has the same id")
                seen.add(key)
            except self.inactive._Stays as exc:
                yield self._item("schedules", f"place:{place}", name, STAYS, str(exc))
                continue
            content = self.inactive._content(fields)
            receipt = records.receipt(key)
            there = receipt is not None and records.has(receipt["job_id"])
            reason = "" if not there else "it was imported before" if receipt["payload_hash"] == content else (
                "it changed there since; the one here was not changed")
            yield self._item("schedules", key, name, SAME if there else NEW, reason, left_behind=tuple(dropped),
                             details=(f"When: {fields['schedule_text']}", _exact(f"Does: {fields['action'].get('prompt')}"),
                                      f"There it delivered to: {delivered}"),
                             content=content, payload=(fields, key, content))

    def _tokens(self) -> Iterator[Item]:
        store = None
        if _secrets_file().exists():                         # a store that is opened is also made
            from agents.core.secrets import SecretStore

            store = SecretStore(path=_secrets_file())
        for token in self.importer.collect_tokens(self.source):
            there = store.get(token.name) if store is not None else None
            above = any(item.section == "tokens" and item.name == token.name and item.payload for item in self.before)
            status = NEW if there is None else SAME if there == token.value else CONFLICT
            reason = {SAME: "it is in the encrypted store already",
                      CONFLICT: "Nerva holds another value under this name; it was not changed"}.get(status, "")
            yield self._item("tokens", token.name, token.name, status, reason,
                             details=(f"From {token.origin_file}", f"{len(token.value)} characters, not shown",
                                      *((LISTED_ABOVE,) if status == NEW and above else ())),
                             content=token.value, payload=token.value if status == NEW else None)


HOLDS_KEY = "it looks like it holds a key, which is not copied this way"
LISTED_ABOVE = "Another one of this name is listed above. Only the first you bring over is saved."
TERMINAL_OFF = ("the terminal is off here, or not open to your main agent, so a command cannot run at all. Turn it on "
                "(JARVIS_TERMINAL_TARGETS and JARVIS_TERMINAL_LOCAL_HOST), then read the plan again")


def _exact(text: str) -> str:
    """*text* whole, with what a page would not show, or show in another order, written out."""
    return "".join(char if char.isprintable() or char == "\n" else f"\\u{ord(char):04x}" for char in text)


def other_files(folder: Path | None, most: int = 20) -> tuple[str, ...]:
    """What an import leaves of a skill's folder: only its SKILL.md is read. A folder in it is one name."""
    try:
        names = sorted(path.name for path in folder.iterdir() if path.name != "SKILL.md") if folder else []
    except OSError:
        return ("its other files, which could not be listed",)
    return (*names[:most], *([f"{len(names) - most} more files"] if len(names) > most else []))


def _flags(found: Any) -> tuple[str, ...]:
    return tuple(sorted({str(flag) for flag in found or ()}))


def _bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _put(path: Path, data: bytes) -> None:
    from agents.core.archive_safe import atomic_write

    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(path) as file:
        file.write(data)


def _persona_file(source: str) -> Path:
    return data_path("imports", source, "persona_preview.md")


def _saved_server(row: dict) -> dict:
    """*row* exactly as the hub saves it once it holds the server."""
    from agents.core.mcp.client import MCPManager

    manager = MCPManager()
    manager.load_from_config([row])
    return manager.to_config()[0]


def _definition(row: dict) -> str:
    return _sha([row.get(name) or None for name in _DEFINITION])


# ── the record of an import ──────────────────────────────────────────────────


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Run:
    """One import's record: a file of lines that is only ever added to. The last line about an
    item says how it stands. ``writing`` is what a crash leaves."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.head: dict[str, Any] = {}
        self.items: dict[str, dict[str, Any]] = {}
        self.memory: dict[str, str] = {}       # what this undo said about each memory line

    @classmethod
    def start(cls, chosen: list[Item]) -> Run:
        folder = data_path("imports", "runs")
        folder.mkdir(parents=True, exist_ok=True)
        run = cls(folder / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}.jsonl")
        run._add({"started_at": _now(), "chosen": len(chosen), "sources": sorted({item.source for item in chosen})})
        return run

    @classmethod
    def open(cls, ident: str) -> Run | None:
        path = data_path("imports", "runs", f"{ident}.jsonl")
        if not _RUN_ID.fullmatch(ident) or not path.is_file():
            return None
        run = cls(path)
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                run._take(json.loads(line))
            except (ValueError, AttributeError):
                continue                       # the end of a line that a crash cut short
        return run

    @property
    def id(self) -> str:
        return self.path.stem

    def _take(self, line: dict) -> None:
        if ident := line.get("item"):
            self.items[ident] = {**self.items.get(ident, {}), **line}
        else:
            self.head.update(line)

    def _add(self, line: dict) -> None:
        if not self.path.exists():
            self.path.touch(mode=0o600)
        with self.path.open("ab+") as file:
            # A line that a crash cut short is ended first, so this one is not lost with it.
            if file.seek(0, os.SEEK_END):
                file.seek(-1, os.SEEK_END)
                if file.read(1) != b"\n":
                    file.write(b"\n")
            file.write(json.dumps(line, ensure_ascii=False).encode("utf-8") + b"\n")
            file.flush()
        self._take(line)

    def note(self, ident: str, state: str, reason: str = "", **more: Any) -> None:
        self._add({"item": ident, "state": state, "reason": reason, "at": _now(), **more})


# ── bringing over ────────────────────────────────────────────────────────────


def _refuse_while_stopped() -> None:
    from agents.core import estop, safe_mode
    from agents.core.security.capability import KillSwitch

    if safe_mode.enabled():
        raise Refused("safe_mode", "Nothing is moved in safe mode. Restart Nerva normally first.")
    if estop.is_engaged():
        raise Refused("estop_engaged", "The emergency stop is engaged, so nothing was brought over. Lift it first.")
    kill = KillSwitch(data_path("kill_switch.json"))
    if any(kill.is_halted(scope) for scope in ("import", "mcp", "jobs")):
        raise Refused("kill_switch_engaged", "The kill switch is engaged, so nothing was brought over. Release it first.")


@contextlib.contextmanager
def _alone(hub: Hub) -> Iterator[None]:
    if hub.busy:
        raise Refused("busy", "Another import or undo is still running. Try again when it is done.")
    hub.busy = True
    try:
        yield
    finally:
        hub.busy = False


async def apply(hub: Hub, plan: str, ids: Iterable[str]) -> dict[str, Any]:
    """Bring over the lines *ids* of the plan with the digest *plan*, or :class:`Refused`."""
    from agents.core import estop
    from agents.core.kernel.budget import one_request

    with _alone(hub):
        _refuse_while_stopped()
        wanted = set(ids)
        now = await asyncio.to_thread(build, hub)
        if not hmac.compare_digest(now.digest, plan):
            raise Refused("plan_changed", "Something changed since you read this plan, here or in the other assistant. "
                                          "Nothing was brought over. Read the plan again.")
        chosen = [item for item in now.items if item.id in wanted]
        if not chosen or len(chosen) != len(wanted) or any(item.status not in SELECTABLE for item in chosen):
            raise Refused("not_selectable", "Choose at least one line of the plan that can be brought over.", 422)
        if sum(item.section == "permissions" for item in chosen) > MAX_CARDS:
            raise Refused("too_many_cards", f"Choose at most {MAX_CARDS} permissions at once: each is a card you decide.", 422)
        if any(item.section == "mcp" for item in chosen) and (why := await hub.mcp_refusal()):
            raise Refused("mcp_servers_held", why)
        run = await asyncio.to_thread(Run.start, chosen)
        with one_request():                    # one press of one button, not a runaway loop
            for item in chosen:
                if estop.is_engaged():
                    run.note(item.id, "failed", "the emergency stop was engaged before its turn", section=item.section,
                             source=item.source, name=_kept_name(item))
                    continue
                await _bring(hub, run, item)
        await _settle(hub, {item.section for item in chosen})
        counts = _counts(run)
        hub.audit("migration.apply", "the owner brought over chosen lines of an import plan",
                  {"run": run.id, "sources": run.head["sources"], **counts})
        return {"ok": True, **await asyncio.to_thread(_view, hub, run)}


async def _reload_skills(hub: Hub) -> None:
    try:
        await hub.rediscover()
    except Exception:                          # the files are written; the next start of the hub reads them
        logger.warning("the skills could not be loaded again after an import", exc_info=True)


async def _settle(hub: Hub, sections: set[str]) -> None:
    if "skills" in sections:
        await _reload_skills(hub)
    store = getattr(hub.orch, "memory_proposals", None)
    if "memory" in sections and store is not None:
        await hub.orch._offer_imported_memory(store)


def _counts(run: Run) -> dict[str, int]:
    states = [item.get("state") for item in run.items.values()]
    return {state: states.count(state) for state in ("done", "failed", "undone", "kept") if state in states}


def _kept_name(item: Item) -> str:
    """The name for the record. The text of a memory is not kept there: a forget would miss it."""
    return "" if item.section == "memory" else item.name


async def _bring(hub: Hub, run: Run, item: Item) -> None:
    step = _STEPS[item.section]
    about = {"section": item.section, "source": item.source, "name": _kept_name(item)}
    try:
        run.note(item.id, "writing", back=await asyncio.to_thread(step.before, run, item), **about)
        why = await step.bring(hub, item)
        state = "failed" if why else "done"
    except Exception:
        # It may have been written before it failed, so an undo looks for it.
        logger.warning("an imported %s could not be brought over", item.section, exc_info=True)
        state, why = "writing", "it stopped with an error; look in the hub's log"
    run.note(item.id, state, why, **about)


# ── one kind of thing at a time ──────────────────────────────────────────────


class _Step:
    """How one kind is brought over (:meth:`bring`) and taken back (:meth:`take`). Both answer
    why not, or ``""``. ``back`` is what :meth:`before` wrote into the record first."""

    def before(self, run: Run, item: Item) -> dict[str, Any]:
        raise NotImplementedError

    #: What in ``back`` says that two imports brought the same thing. Without it, :meth:`take` can tell.
    same: tuple[str, ...] = ()

    async def bring(self, hub: Hub, item: Item) -> str:
        raise NotImplementedError

    async def take(self, hub: Hub, run: Run, back: dict) -> str:
        raise NotImplementedError

    def now(self, hub: Hub, back: dict) -> str:
        """How it stands, for the list of imports. Blocking."""
        return ""


class _Skill(_Step):
    same = ("slug", "sha256")

    def before(self, run: Run, item: Item) -> dict[str, Any]:
        _reader, _folder, row = item.payload
        return {"slug": row["slug"], "sha256": row["sha256"], "at": _now()}

    async def bring(self, hub: Hub, item: Item) -> str:
        reader, folder, row = item.payload
        result = await asyncio.to_thread(
            lambda: asyncio.run(reader.runner()._install_skill(hub.orch.skill_importer, folder, row)))
        if result["status"] in ("imported", "reimported"):
            return ""
        why = str(result.get("reason") or result["status"])
        return skill_reason(why)

    async def take(self, hub: Hub, run: Run, back: dict) -> str:
        return await asyncio.to_thread(self._take, hub, back)

    @staticmethod
    def _take(hub: Hub, back: dict) -> str:
        from agents.core.skills import mutation_ledger

        folder = hub.skills_dir / back["slug"]
        if not folder.exists():
            return ""
        if folder.is_symlink() or {path.name for path in folder.iterdir()} - _SKILL_FILES or (
                hashlib.sha256(_bytes(folder / "SKILL.md") or b"").hexdigest() != back["sha256"]):
            return _CHANGED_SINCE
        ledger, loader, roots = mutation_ledger.ledger(), hub.orch.skills, [hub.skills_dir]
        started = datetime.fromisoformat(back["at"])
        try:
            entries = [entry for entry in ledger.history(back["slug"], limit=200)["entries"]
                       if entry.get("operation") in ("import", "reimport") and entry.get("folder") == back["slug"]
                       and datetime.fromisoformat(entry["at"]) >= started]
            shown = ledger.preview(entries[-1]["id"], loader=loader, roots=roots) if entries else None
            if shown is None:
                return "the skill ledger has no record of its import any more; remove it in Skills"
            result = ({"ok": False, "reason": shown["reason"]} if not shown["restorable"] else
                      ledger.restore(entries[-1]["id"], expected_current=shown["current"], loader=loader, roots=roots))
        except mutation_ledger.SkillLedgerError as exc:
            result = {"ok": False, "reason": exc.reason}
        if result["ok"] or result["reason"] == "already_restored":
            return ""
        return f"the skill ledger did not take it back: {str(result['reason']).replace('_', ' ')}"

    def now(self, hub: Hub, back: dict) -> str:
        folder = hub.skills_dir / back["slug"]
        if not folder.is_dir():
            return "removed since"
        return "waits for your review" if (folder / "PENDING_REVIEW").exists() else "approved by you"


class _Persona(_Step):
    same = ("source", "sha256")

    def before(self, run: Run, item: Item) -> dict[str, Any]:
        target, text = item.payload
        earlier = _bytes(target)
        kept = ""
        if earlier is not None:
            kept = f"{run.id}-{item.source}-persona.md"
            _put(run.path.parent / kept, earlier)
        return {"source": item.source, "sha256": hashlib.sha256(text).hexdigest(), "earlier": kept}

    async def bring(self, hub: Hub, item: Item) -> str:
        target, text = item.payload
        await asyncio.to_thread(_put, target, text)
        return ""

    async def take(self, hub: Hub, run: Run, back: dict) -> str:
        target = _persona_file(back["source"])
        there = _bytes(target)
        kept = run.path.parent / Path(back["earlier"]).name if back["earlier"] else None
        if there is None and kept is None:
            return ""
        if there is not None and hashlib.sha256(there).hexdigest() != back["sha256"]:
            return "" if kept is not None and there == _bytes(kept) else _CHANGED_SINCE
        if kept is None:
            target.unlink()
            return ""
        earlier = _bytes(kept)
        if earlier is None:
            return "the earlier preview file was not kept"
        _put(target, earlier)
        return ""

    def now(self, hub: Hub, back: dict) -> str:
        return "a preview file, read by no agent" if _persona_file(back["source"]).exists() else "removed since"


class _Memory(_Step):
    def before(self, run: Run, item: Item) -> dict[str, Any]:
        _runner, fact = item.payload
        return {"fingerprint": fact.fingerprint}

    async def bring(self, hub: Hub, item: Item) -> str:
        from agents.core.learning.imported_memory import PendingMemoryStore

        runner, fact = item.payload

        def write() -> dict:
            runner.pending_store = PendingMemoryStore(_imports_db())
            return runner._mediate(fact)

        result = await asyncio.to_thread(write)
        return "" if result["status"] in ("queued", "already_pending") else str(result["reason"] or result["status"])

    async def take(self, hub: Hub, run: Run, back: dict) -> str:
        from agents.core.learning import imported_memory
        from agents.core.learning.direct_memory import settle_off_loop

        store = getattr(hub.orch, "memory_proposals", None)
        if store is None:
            return "the memory review is not available on this hub"
        if back["fingerprint"] not in run.memory:
            # Together: one question can stand for the same line of two assistants.
            lines = [item["back"]["fingerprint"] for item in run.items.values()
                     if item.get("section") == "memory" and _open(item)]
            run.memory = await settle_off_loop(
                imported_memory.take_back, store, getattr(hub.orch, "action_approvals", None), _imports_db(), lines,
                lambda text: _forget_note(hub.orch, text))
        return run.memory[back["fingerprint"]]

    def now(self, hub: Hub, back: dict) -> str:
        from agents.core.learning.imported_memory import ImportedMemoryView

        return {"pending": "waits for you in Long-term memory", "approved": "approved by you",
                "rejected": "declined by you"}.get(ImportedMemoryView(_imports_db()).status(back["fingerprint"]) or "",
                                                   "removed since")


def _forget_note(orch: Any, text: str) -> str:
    """Take one exact text out of the agent notes, the way the owner does it on the TODAY card."""
    from agents.core.learning.imported_memory import ABSENT
    from agents.core.memory_tool import MemoryToolError, owner_change
    from agents.core.routers.memory_kg import _memory_module

    try:
        owner_change(_memory_module(orch), "memory", text, None, audit=getattr(orch, "intent_log", None))
    except MemoryToolError as exc:
        return ABSENT if exc.reason == "memory_no_match" else f"memory could not be changed: {exc.detail}"
    return ""


class _Server(_Step):
    same = ("name", "definition")

    def before(self, run: Run, item: Item) -> dict[str, Any]:
        return {"name": item.payload["name"], "definition": _definition(item.payload)}

    async def bring(self, hub: Hub, item: Item) -> str:
        return await hub.mcp_add(item.payload)

    async def take(self, hub: Hub, run: Run, back: dict) -> str:
        from scripts.import_inactive import _left_keys

        row = self._row(hub, back)
        if row is None:
            return ""
        if _definition(row) != back["definition"]:
            return _CHANGED_SINCE
        if await asyncio.to_thread(self._removed_since, hub, back["name"], run.head.get("started_at", "")):
            return _YOURS_SINCE
        try:
            if back["name"] in await asyncio.to_thread(_left_keys, _root()):
                return "you gave it keys or signed it in since; remove it in MCP servers, which deletes them"
        except ValueError:
            return "Nerva's encrypted store could not be read, so it stays"
        return await hub.mcp_remove(back["name"])

    @staticmethod
    def _removed_since(hub: Hub, name: str, start: str) -> bool:
        """Whether the audit log saw a server of this name go after the import: what has the name now is another."""
        log = getattr(hub.orch, "intent_log", None)
        if not callable(getattr(log, "list", None)) or not start:
            return False
        began = datetime.fromisoformat(start).timestamp()
        return any(entry.get("action") == "mcp.remove" and entry.get("ts", 0) > began and about.get("server") == name
                   and not about.get("incomplete") for entry in log.list(limit=_AUDIT_READ)
                   if isinstance(about := entry.get("metadata"), dict))

    @staticmethod
    def _row(hub: Hub, back: dict) -> dict | None:
        return next((row for row in hub.mcp_rows() if row.get("name") == back["name"]), None)

    def now(self, hub: Hub, back: dict) -> str:
        row = self._row(hub, back)
        return "removed since" if row is None else (
            "not connected, waits for you in MCP servers" if row.get("imported") else "approved by you")


class _Permission(_Step):
    same = ("key",)

    def before(self, run: Run, item: Item) -> dict[str, Any]:
        return {"key": item.content}

    async def bring(self, hub: Hub, item: Item) -> str:
        from agents.core.autonomy.command_rules import CommandRuleRefused

        terms, label = item.payload
        try:
            # On the loop: the intake schedules the card's notification there.
            hub.rules.request_terms(terms, came_from=label)
        except CommandRuleRefused as exc:
            return str(exc)
        return ""

    async def take(self, hub: Hub, run: Run, back: dict) -> str:
        from agents.core.autonomy.command_rules import IMPORT_UNDONE, CommandRuleRefused
        from agents.core.autonomy.queue import TaskQueueError

        try:
            if hub.rules is None:
                raise CommandRuleRefused("unavailable")
            standing, what = (await asyncio.to_thread(hub.rules.standings)).get(back["key"], ("", None))
        except CommandRuleRefused as exc:
            return str(exc)
        asked_by = what.reason if standing == "active" else what.payload.get("reason") if standing == "waiting" else None
        if asked_by is not None and not str(asked_by).startswith("imported from "):
            return "you asked for the same rule yourself since, so it stays"
        if standing == "active":
            await asyncio.to_thread(hub.orch.permission_ledger.revoke, what.id, by="owner", reason="its import was undone")
        elif standing == "waiting":
            try:
                await hub.orch.autonomy.apply_decision(what.id, "reject", decided_by=IMPORT_UNDONE)
            except TaskQueueError:
                return "your answer to its card is being carried out; try again in a moment"
        return ""

    def now(self, hub: Hub, back: dict) -> str:
        standing = hub.rules.standings().get(back["key"], ("",))[0] if hub.rules is not None else ""
        return {"active": "approved by you, in force", "waiting": "its card waits in the Decision inbox",
                "declined": "declined by you"}.get(standing, "not in force")


class _Schedule(_Step):
    same = ("key",)

    def before(self, run: Run, item: Item) -> dict[str, Any]:
        _fields, key, content = item.payload
        return {"key": key, "content": content}

    async def bring(self, hub: Hub, item: Item) -> str:
        fields, key, content = item.payload

        def write() -> str:
            store = hub.jobs.store
            if (receipt := store.create_receipt(key)) is not None:      # deleted here since, and asked for again
                store.forget_create(key, receipt["job_id"])
            try:
                store.create(**fields, create_key=key, payload_hash=content)
            except ValueError as exc:
                return str(exc)
            return ""

        return await asyncio.to_thread(write)

    async def take(self, hub: Hub, run: Run, back: dict) -> str:
        if hub.jobs is None:
            return "jobs are not available on this hub"
        store = hub.jobs.store
        receipt = await asyncio.to_thread(store.create_receipt, back["key"])
        if receipt is None:
            return ""
        job = await asyncio.to_thread(store.get, receipt["job_id"])
        if job is not None:
            if not self._same(job, back):
                return _CHANGED_SINCE
            hub.jobs.delete(job.id)            # on the loop: it leaves the scheduler too
        await asyncio.to_thread(store.forget_create, back["key"], receipt["job_id"])
        return ""

    @staticmethod
    def _same(job: Any, back: dict) -> bool:
        from scripts.import_inactive import _content

        return _content({"name": job.name, "schedule_text": job.schedule_text, "action": job.action,
                         "options": job.options}) == back["content"]

    def now(self, hub: Hub, back: dict) -> str:
        receipt = hub.jobs.store.create_receipt(back["key"]) if hub.jobs is not None else None
        job = hub.jobs.store.get(receipt["job_id"]) if receipt else None
        return "removed since" if job is None else "paused, waits for you in Jobs" if job.paused_reason else "resumed by you"


class _Token(_Step):
    same = ("name",)

    def before(self, run: Run, item: Item) -> dict[str, Any]:
        salt = secrets.token_hex(16)
        return {"name": item.key, "salt": salt, "check": self._check(item.payload, salt)}

    @staticmethod
    def _check(value: str, salt: str) -> str:
        # Slow on purpose: the record is a plain file, and a short value could be guessed from it.
        return hashlib.pbkdf2_hmac("sha256", value.encode("utf-8"), bytes.fromhex(salt), 300_000).hex()

    @staticmethod
    def _store() -> Any:
        from agents.core.secrets import SecretStore

        return SecretStore(path=_secrets_file())

    async def bring(self, hub: Hub, item: Item) -> str:
        def write() -> str:
            store = self._store()
            if store.get(item.key) not in (None, item.payload):
                return "Nerva holds another value under this name; it was not changed"
            store.set(item.key, item.payload)
            return ""

        return await asyncio.to_thread(write)

    async def take(self, hub: Hub, run: Run, back: dict) -> str:
        def write() -> str:
            if not _secrets_file().exists():
                return ""
            store = self._store()
            there = store.get(back["name"])
            if there is None:
                return ""
            if not hmac.compare_digest(self._check(there, back["salt"]), back["check"]):
                return _CHANGED_SINCE
            store.delete(back["name"])
            return ""

        return await asyncio.to_thread(write)

    def now(self, hub: Hub, back: dict) -> str:
        there = _secrets_file().exists() and back["name"] in self._store()
        return "in the encrypted store" if there else "removed since"


_STEPS: dict[str, _Step] = {"skills": _Skill(), "persona": _Persona(), "memory": _Memory(), "mcp": _Server(),
                            "permissions": _Permission(), "schedules": _Schedule(), "tokens": _Token()}


# ── the imports made so far, and taking one back ─────────────────────────────


def _view(hub: Hub, run: Run) -> dict[str, Any]:
    """One import for the page. Blocking."""
    lines = _memory_lines() if any(item.get("section") == "memory" for item in run.items.values()) else {}
    items = []
    for ident, item in run.items.items():
        if item.get("section") not in _STEPS:
            continue
        back, state = item.get("back") or {}, item["state"]
        name = item.get("name") or lines.get(back.get("fingerprint", "")) or "a line of memory"
        now = ""
        if state in ("done", "kept"):
            try:
                now = _STEPS[item["section"]].now(hub, back)
            except Exception:
                logger.warning("how an imported %s stands could not be read", item["section"], exc_info=True)
                now = "could not be read now"
        items.append({"id": ident, "section": item["section"], "source": item.get("source", ""), "name": name,
                      "state": "interrupted" if state == "writing" else state, "reason": item.get("reason", ""), "now": now})
    return {"id": run.id, "started_at": run.head.get("started_at", ""), "sources": run.head.get("sources", []),
            "chosen": run.head.get("chosen", len(items)), "undoable": any(_open(item) for item in run.items.values()),
            "items": items}


def _open(item: dict) -> bool:
    """Whether an undo has something to look for."""
    return item.get("state") in ("done", "writing", "kept") and item.get("section") in _STEPS and "back" in item


def _memory_lines() -> dict[str, str]:
    """The text of the imported lines, from the one file that a forget empties. A line that looks
    like it holds a key is not shown."""
    from agents.core.learning.imported_memory import PendingMemoryStore
    from scripts.import_inactive import Keys

    if not _imports_db().is_file():
        return {}
    keys = Keys()
    return {row["fingerprint"]: keys.label(row["line"], _SHOWN) for row in PendingMemoryStore(_imports_db()).list()}


def runs(hub: Hub) -> dict[str, Any]:
    """The newest imports first. Blocking."""
    folder = data_path("imports", "runs")
    names = sorted((path.stem for path in folder.glob("*.jsonl")), reverse=True) if folder.is_dir() else []
    found = [run for name in names[:_RUNS_SHOWN] if (run := Run.open(name)) is not None]
    return {"runs": [_view(hub, run) for run in found], "total": len(names)}


def _what(item: dict) -> tuple:
    step = _STEPS[item["section"]]
    return (item["section"], *(item["back"].get(name) for name in step.same))


def _brought_later(run: Run) -> set[tuple]:
    """What an import after *run* brought over and still has. An import offers only what is not
    here, so if both brought the same thing, the one of *run* was gone by then. Blocking."""
    others = [Run.open(path.stem) for path in run.path.parent.glob("*.jsonl") if path != run.path]
    return {_what(item) for other in others
            if other is not None and other.head.get("started_at", "") > run.head.get("started_at", "")
            for item in other.items.values() if _open(item) and _STEPS[item["section"]].same}


async def undo(hub: Hub, ident: str) -> dict[str, Any]:
    """Take the import *ident* back, as far as it is still what was brought over. The emergency
    stop does not hold it: nothing new starts."""
    from agents.core import safe_mode

    with _alone(hub):
        if safe_mode.enabled():                # it holds no servers and no skills then, and would find nothing
            raise Refused("safe_mode", "Nothing is undone in safe mode. Restart Nerva normally first.")
        run = await asyncio.to_thread(Run.open, ident)
        if run is None:
            raise Refused("unknown_import", "There is no record of this import.", 404)
        waiting = [(key, item) for key, item in run.items.items() if _open(item)]
        if not waiting:
            raise Refused("nothing_to_undo", "This import was undone already, or brought nothing over.")
        later = await asyncio.to_thread(_brought_later, run)
        for key, item in reversed(waiting):
            try:
                why = _LATER if _what(item) in later else await _STEPS[item["section"]].take(hub, run, item["back"])
            except Exception:
                logger.warning("an imported %s could not be taken back", item["section"], exc_info=True)
                why = "it could not be taken back; look in the hub's log"
            await asyncio.to_thread(run.note, key, "kept" if why else "undone", why)
        if any(item["section"] == "skills" for _key, item in waiting):
            await _reload_skills(hub)
        hub.audit("migration.undo", "the owner took an import back", {"run": run.id, **_counts(run)})
        return {"ok": True, **await asyncio.to_thread(_view, hub, run)}


__all__ = ["MAX_CARDS", "SECTIONS", "Hub", "Item", "Plan", "Refused", "apply", "build", "other_files", "runs", "skill_reason",
           "sources", "undo"]
