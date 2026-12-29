#!/usr/bin/env python3
"""nerva_import.py — one-command migration from Hermes Agent / OpenClaw / Claude Code.

    python -m agents.cli.nerva import preview-hermes --source-root SOURCE --destination-root TARGET
    python scripts/nerva_import.py --from hermes            # dry run: plan only
    python scripts/nerva_import.py --from all --apply       # write, still gated
    python scripts/nerva_import.py --from all --apply --update   # re-import changed skills

What each foreign artefact becomes (and what it never becomes):

* **skills**   → copied into the skills tree **quarantined** (``PENDING_REVIEW``):
  registered for owner review, never exec'd in-process until approved (CDX-8).
  Every write crosses the ``skill.install`` kind of the real Action Kernel
  (``kernel.authorize`` with the persisted kill switch, re-read per decision):
  a DENY — an engaged kill switch — writes nothing, and the ``external`` origin
  keeps even a policy GRANT at QUEUE, so every write lands quarantined.
  A re-run re-detects each imported skill against its recorded source file and
  digest: ``unchanged`` / ``changed`` (both digests + a bounded diff) /
  ``source_removed`` / ``source_renamed``, and follows a folder moved inside the
  install (``source_moved``). ``--apply --update`` re-imports only the changed
  ones: the current copy is backed up under ``data/imports/skill_backups``, the
  skill goes back to ``PENDING_REVIEW`` and the owner's approval of the old bytes
  is revoked. Import-once, never a live scan of a foreign directory (H344).
* **persona**  (SOUL.md / USER.md / IDENTITY.md / CLAUDE.md) → a *preview* file under
  ``data/imports/<source>/persona_preview.md``. It never overwrites an agent's
  ``SOUL.local.md`` — adopting a persona stays an owner edit.
* **memory**   (MEMORY.md) → facts marked **tainted** (``security.taint``) that each
  cross the ``kg.write`` kernel kind through an *injected* authorizer. The default
  authorizer only ever QUEUEs: facts land in ``data/imports/imports.db``, and the hub
  asks the owner about each in its memory review (``learning/imported_memory.py``).
  Injection-flagged lines are denied at the contract and reported, not queued.
* **tokens**   (.env / openclaw.json / settings.json env) → ``SecretStore`` under the
  original name, never printed (reports carry a masked form only). Copied only when
  ``--only`` names ``tokens``; otherwise the report says how many were left behind.

* **mcp** (every assistant) and **schedules** (``cron/jobs.json``, Hermes only) → a server
  the hub never connects by itself and a paused job that delivers nowhere, without values,
  headers or consents (``scripts/import_inactive.py``). Brought over only when ``--only`` names
  them, and only while the profile's hub is stopped; otherwise the report counts them.

Default is a dry run that writes nothing; ``--apply`` is the owner's explicit
opt-in. No network, no subprocesses, no symlink following.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.automation_contracts import (  # noqa: E402
    ContractTemplate,
    contract_denial,
    predicate,
)
from agents.core.learning.imported_memory import (  # noqa: E402, F401 - also this module's names for its callers
    APPROVED,
    KG_WRITE_KIND,
    PENDING,
    REJECTED,
    ImportedMemoryView,
    PendingMemoryStore,
)
from agents.core.migration_plan import other_files, skill_reason  # noqa: E402
from agents.core.security import quarantine, taint  # noqa: E402
from agents.core.skills.importer import (  # noqa: E402
    MIGRATION_SOURCES,
    DetectedSource,
    SkillImporter,
    detect_sources,
    install_root,
    linked_reason,
    linked_sources,
    rescan_imported,
)
from scripts import import_inactive  # noqa: E402

SKILL_INSTALL_KIND = "skill.install"
IMPORT_ORIGIN = "external"
SECTIONS: tuple[str, ...] = ("skills", "persona", "memory", "tokens", *import_inactive.SECTIONS)
#: What an import copies when the person names nothing: never the tokens.
DEFAULT_SECTIONS: tuple[str, ...] = ("skills", "persona", "memory")

ONLY_HELP = (f"comma list: {','.join(SECTIONS)} (default {','.join(DEFAULT_SECTIONS)}: tokens, MCP servers and "
             "schedules are brought over only when named)")

_MAX_FACTS_PER_FILE = 200
#: A longer line could never be saved whole (``core_block.MEMORY_CHAR_BUDGET``): it is left out and counted.
_MAX_OBJECT_CHARS = 2000
_MAX_PERSONA_CHARS = 64 * 1024
#: What becomes of a skill whose SKILL.md is, or can be, here.
_SKILL_COMES = ("would_import", "imported", "changed", "reimported", "unchanged")
#: Names of left files that a report and a manifest.json list for one skill, and how many a line of text shows.
MAX_LEFT_NAMES = 200
_NAMES_SHOWN = 20
_PREDICATE_RE = re.compile(r"[^a-z0-9]+")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
_KV_RE = re.compile(r"^\**([A-Za-z][A-Za-z0-9 _/-]{0,63})\**\s*[:=]\s*(.+)$")
_ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")
_SECRET_NAME_RE = re.compile(r"(token|secret|password|passwd|api[_-]?key|_key$|^key$)", re.I)


# ── kg.write contract for imported (tainted) memory ──────────────────────────


def _memory_import_contract() -> ContractTemplate:
    """Admissibility for an imported memory fact presented as a ``kg.write``.

    Sits *in front of* the injected authorizer: a fact must be an ``add_fact``,
    must carry the taint flag (imported text is untrusted by construction), must
    name an ``import:<source>`` origin, and must be free of injection patterns.
    ``requires_approval=True`` — an admissible fact is still QUEUE-tier.
    """

    def kg_write_kind(view, now):
        return view.get("kind") == KG_WRITE_KIND

    def add_fact_op(view, now):
        return view.get("op") == "add_fact"

    def tainted(view, now):
        return view.get(taint.TAINT_KEY) is True

    def import_origin(view, now):
        source = view.get("taint_source") or ""
        return source.startswith("import:") and source[len("import:"):] in MIGRATION_SOURCES

    def clean(view, now):
        return not view.get("injection_flags")

    return ContractTemplate(
        kind=KG_WRITE_KIND,
        constraints=(
            predicate("kg_write_kind", kg_write_kind, reason="invalid_kind"),
            predicate("add_fact_operation", add_fact_op, reason="unknown_operation"),
            predicate("tainted_import", tainted, reason="untainted_import"),
            predicate("import_origin", import_origin, reason="unknown_import_origin"),
            predicate("no_injection", clean, reason="injection_detected"),
        ),
        requires_approval=True,
        description="Imported memory facts (tainted) proposed as knowledge-graph writes.",
    )


MEMORY_IMPORT_CONTRACT = _memory_import_contract()


# ── skill.install contract for imported (quarantined) skills ─────────────────

SKILL_IMPORT_OPS: frozenset[str] = frozenset({"import", "reimport"})
# The importer's slug alphabet (agents/core/skills/importer.py ``_SLUG_RE``).
_SKILL_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}")


def _is_sha256(value) -> bool:
    return isinstance(value, str) and _SHA256_HEX_RE.fullmatch(value) is not None


def _skill_import_contract() -> ContractTemplate:
    """Admissibility for writing an imported skill into the skills tree (``skill.install``).

    In front of the injected authorizer, like the memory contract: the write must be
    an ``import`` or ``reimport``, name a safe slug, land **quarantined**, carry the
    taint flag with an ``import:<source>`` origin, and name the exact bytes by digest
    (a re-import also names the digest it replaces). Injection hits are reported to
    the owner but do not deny: the skill is quarantined either way.
    ``requires_approval=True`` — an admissible write is still owner-reviewed.
    """

    def skill_install_kind(view, now):
        return view.get("kind") == SKILL_INSTALL_KIND

    def import_operation(view, now):
        return view.get("op") in SKILL_IMPORT_OPS and view.get("action") == "install"

    def safe_name(view, now):
        name = view.get("name")
        return isinstance(name, str) and _SKILL_SLUG_RE.fullmatch(name) is not None

    def quarantined(view, now):
        return view.get("quarantined") is True

    def tainted(view, now):
        return view.get(taint.TAINT_KEY) is True

    def import_origin(view, now):
        source = view.get("source")
        return source in MIGRATION_SOURCES and view.get("taint_source") == f"import:{source}"

    def digests(view, now):
        if not _is_sha256(view.get("content_sha256")):
            return False
        return view.get("op") != "reimport" or _is_sha256(view.get("previous_sha256"))

    return ContractTemplate(
        kind=SKILL_INSTALL_KIND,
        constraints=(
            predicate("skill_install_kind", skill_install_kind, reason="invalid_kind"),
            predicate("import_operation", import_operation, reason="unknown_operation"),
            predicate("skill_name_safe", safe_name, reason="invalid_skill_name"),
            predicate("quarantined", quarantined, reason="not_quarantined"),
            predicate("tainted_import", tainted, reason="untainted_import"),
            predicate("import_origin", import_origin, reason="unknown_import_origin"),
            predicate("content_digests", digests, reason="invalid_digest"),
        ),
        requires_approval=True,
        description="Imported skills (quarantined, tainted) written into the skills tree.",
    )


SKILL_IMPORT_CONTRACT = _skill_import_contract()


def skill_import_payload(probe: dict, source: str, op: str) -> dict:
    """The ``skill.install`` payload for one probed skill: ids and digests only,
    never the SKILL.md body (audit hygiene, as the memory payload)."""
    payload = {
        "op": op,
        "action": "install",
        "name": probe.get("slug"),
        "source": source,
        "content_sha256": probe.get("sha256"),
        "quarantined": True,
        taint.TAINT_KEY: True,
        "taint_source": f"import:{source}",
        "injection_flags": list(probe.get("injection_flags") or []),
    }
    if op == "reimport":
        payload["previous_sha256"] = probe.get("old_sha256")
    return payload


# ── memory facts ─────────────────────────────────────────────────────────────


def _canonical(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


@dataclass(frozen=True)
class MemoryFact:
    """One line of a foreign MEMORY.md, as a tainted knowledge-graph proposal."""

    subject: str
    predicate: str
    object: str
    source: str
    origin_file: str
    injection_flags: tuple[str, ...] = ()
    line: str = ""                       # as written in the file, without its bullet
    places: tuple[tuple[str, int], ...] = ()    # each file and line number it stands at

    def __post_init__(self) -> None:
        if self.source not in MIGRATION_SOURCES:
            raise ValueError(f"unknown migration source: {self.source!r}")
        if not self.subject or not self.predicate or not self.object:
            raise ValueError("subject, predicate and object must be non-empty")
        if len(self.object) > _MAX_OBJECT_CHARS:
            raise ValueError("object exceeds the import bound")
        if not isinstance(self.injection_flags, tuple):
            raise TypeError("injection_flags must be a tuple")

    @property
    def taint_source(self) -> str:
        return f"import:{self.source}"

    @property
    def fingerprint(self) -> str:
        body = _canonical({
            "subject": self.subject, "predicate": self.predicate,
            "object": self.object, "source": self.source,
        })
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def kernel_payload(self) -> dict:
        """Keys/ids only — never the object value (audit-PII hygiene, as memory_kg)."""
        return {
            "op": "add_fact",
            "subject": self.subject,
            "predicate": self.predicate,
            "fingerprint": self.fingerprint,
            taint.TAINT_KEY: True,
            "taint_source": self.taint_source,
            "injection_flags": list(self.injection_flags),
        }

    def as_dict(self) -> dict:
        return {
            "subject": self.subject,
            "predicate": self.predicate,
            "object": self.object,
            "source": self.source,
            "origin_file": self.origin_file,
            "fingerprint": self.fingerprint,
            "injection_flags": list(self.injection_flags),
            "metadata": taint.mark({}, self.taint_source),
        }


def _predicate_slug(key: str) -> str:
    slug = _PREDICATE_RE.sub("_", key.strip().lower()).strip("_")
    return slug[:64] or "note"


def parse_memory_facts(text: str, source: str, origin_file: str = "") -> tuple[MemoryFact, ...]:
    """MEMORY.md → tainted facts. ``- Key: value`` becomes ``owner <key> value``;
    any other non-empty line (bullet or paragraph) becomes ``owner note <text>``.
    Headings, code fences, separators and blank lines are skipped; output is bounded."""
    return _read_memory(text, source, origin_file)[0]


def _left_out(file: str, reason: str, line: int | None = None) -> dict:
    """Lines of a memory file that are not read: ``lines`` of them from ``line`` to ``last_line``. All None: the file."""
    return {"file": file, "line": line, "last_line": line, "lines": None if line is None else 1, "reason": reason}


def _read_memory(text: str, source: str, origin_file: str) -> tuple[tuple[MemoryFact, ...], list[dict]]:
    """The facts of one MEMORY.md, and where the lines stand that are not read as facts."""
    facts: list[MemoryFact] = []
    left_out: list[dict] = []
    in_fence = False
    block: dict | None = None            # the lines of this code block, or those after the last fact that fits
    number, ended = 0, True
    for raw_line in (text or "").splitlines(keepends=True):
        number += ended                  # lines as an editor counts them: splitlines also parts at a form feed
        ended = raw_line.endswith(("\n", "\r"))
        line = raw_line.rstrip()
        full = len(facts) >= _MAX_FACTS_PER_FILE
        if line.strip().startswith("```"):
            in_fence = not in_fence
            block = block if full else None
            continue
        if in_fence or full:
            if not any(char.isalnum() for char in line) or (not in_fence and line.lstrip().startswith("#")):
                continue
            reason = "too_many" if full else "code_block"
            if block is None and len(left_out) >= _MAX_FACTS_PER_FILE and left_out[-1]["reason"] == reason:
                block = left_out[-1]     # a file of nothing but blocks: the rest of them is one entry
            if block is None or block["reason"] != reason:
                block = _left_out(origin_file, reason, number)
                left_out.append(block)
            else:
                block.update(last_line=number, lines=block["lines"] + 1)
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        bullet = _BULLET_RE.match(line)
        body = (bullet.group(1) if bullet else line).strip()
        if not any(char.isalnum() for char in body):       # "§" between Hermes entries, "---"
            continue
        kv = _KV_RE.match(body)
        if kv and kv.group(2).strip():
            pred, obj = _predicate_slug(kv.group(1)), kv.group(2).strip()
        else:
            pred, obj = "note", body
        if len(obj) > _MAX_OBJECT_CHARS:
            left_out.append(_left_out(origin_file, "too_long", number))
            continue
        facts.append(MemoryFact(
            subject="owner", predicate=pred, object=obj, source=source,
            origin_file=origin_file,
            # The whole line, the way the prompt block that would carry it is scanned.
            injection_flags=tuple(quarantine.detect_injection_normalized(body)), line=body,
            places=((origin_file, number),),
        ))
    return tuple(facts), left_out


# ── tokens ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class TokenCandidate:
    name: str
    value: str = field(repr=False)
    origin_file: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", self.name):
            raise ValueError("token name must be an identifier")
        if not self.value:
            raise ValueError("token value must be non-empty")

    @property
    def masked(self) -> str:
        return f"{self.value[:3]}…({len(self.value)} chars)"

    def as_dict(self) -> dict:
        return {"name": self.name, "masked": self.masked, "origin_file": self.origin_file}


def _token_name(key: str) -> str:
    """*key* as a token name: unchanged when it is one, else the nearest that is (``my-key`` → ``my_key``)."""
    name = re.sub(r"[^A-Za-z0-9_]", "_", key)[:128]
    return f"_{name}"[:128] if name[:1].isdigit() else name


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value.split(" #", 1)[0].strip() if not value.startswith(("'", '"')) else value


def parse_env_tokens(text: str, origin_file: str = "") -> tuple[TokenCandidate, ...]:
    out: list[TokenCandidate] = []
    for line in (text or "").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _ENV_LINE_RE.match(line)
        if not match or not _SECRET_NAME_RE.search(match.group(1)):
            continue
        value = _strip_quotes(match.group(2))
        if value:
            out.append(TokenCandidate(_token_name(match.group(1)), value, origin_file))
    return tuple(out)


def _json_secret_walk(node: Any, path: tuple[str, ...], out: list[TokenCandidate], origin: str) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str):
                _json_secret_walk(value, path + (key,), out, origin)
    elif isinstance(node, str) and node.strip() and path and _SECRET_NAME_RE.search(path[-1]):
        name = "_".join(_PREDICATE_RE.sub("_", part.lower()).strip("_") for part in path).upper()
        name = re.sub(r"_+", "_", name).strip("_")[:128]
        if name and name[0].isdigit():
            name = f"_{name}"
        out.append(TokenCandidate(name, node.strip(), origin))


def parse_json_tokens(text: str, origin_file: str = "", *, prefix: str = "") -> tuple[TokenCandidate, ...]:
    """Secret-looking string leaves of a JSON config (``openclaw.json``,
    Claude Code ``settings.json``), named by their key path (``PREFIX_A_B``)."""
    try:
        data = json.loads(text or "")
    except ValueError:                                     # malformed, or a number too long to read
        return ()
    out: list[TokenCandidate] = []
    root: tuple[str, ...] = (prefix,) if prefix else ()
    if isinstance(data, dict) and isinstance(data.get("env"), dict):
        # Claude Code settings.json carries plain env names — keep them verbatim.
        for key, value in data["env"].items():
            if isinstance(key, str) and isinstance(value, str) and value.strip() and _SECRET_NAME_RE.search(key):
                out.append(TokenCandidate(_token_name(key), value.strip(), origin_file))
        data = {k: v for k, v in data.items() if k != "env"}
    _json_secret_walk(data, root, out, origin_file)
    return tuple(out)


def parse_toml_tokens(text: str, origin_file: str = "", *, prefix: str = "") -> tuple[TokenCandidate, ...]:
    """Secret-looking string leaves of a TOML config (Codex ``~/.codex/config.toml``),
    preserving ``[env]`` keys verbatim and naming nested keys ``PREFIX_A_B``."""
    try:
        data = tomllib.loads(text or "")
    except (tomllib.TOMLDecodeError, ValueError):
        return ()
    if not isinstance(data, dict):
        return ()
    out: list[TokenCandidate] = []
    root: tuple[str, ...] = (prefix,) if prefix else ()
    if isinstance(data.get("env"), dict):
        for key, value in data["env"].items():
            if isinstance(key, str) and isinstance(value, str) and value.strip() and _SECRET_NAME_RE.search(key):
                out.append(TokenCandidate(_token_name(key), value.strip(), origin_file))
        data = {k: v for k, v in data.items() if k != "env"}
    _json_secret_walk(data, root, out, origin_file)
    return tuple(out)


def collect_tokens(source: DetectedSource) -> tuple[TokenCandidate, ...]:
    found: list[TokenCandidate] = []
    seen: set[str] = set()
    for path in source.token_files:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        try:
            if path.suffix == ".json":
                items = parse_json_tokens(text, str(path), prefix=source.source.replace("-", "_"))
            elif path.suffix == ".toml":
                items = parse_toml_tokens(text, str(path), prefix=source.source.replace("-", "_"))
            else:
                items = parse_env_tokens(text, str(path))
        except RecursionError:                             # nested too deep to be a settings file
            continue
        for item in items:
            if "TOKENS" in item.name.upper() and item.value.isdigit():
                continue                                   # a limit (MAX_THINKING_TOKENS=31999), not a secret
            if item.name not in seen:
                seen.add(item.name)
                found.append(item)
    return tuple(found)


# ── persona ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class PersonaPreview:
    source: str
    files: tuple[str, ...]
    text: str = field(repr=False)
    injection_flags: tuple[str, ...] = ()

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    def as_dict(self) -> dict:
        return {
            "source": self.source, "files": list(self.files), "chars": len(self.text),
            "sha256": self.sha256, "injection_flags": list(self.injection_flags),
            "applies_to_soul": False,
        }

    def render(self) -> str:
        head = (
            f"<!-- nerva import preview · source={self.source} · sha256={self.sha256}\n"
            f"     tainted=true · files={', '.join(self.files)}\n"
            "     This is a PREVIEW. It is not loaded into any agent; adopt lines into a\n"
            "     SOUL.local.md yourself. -->\n\n"
        )
        return head + self.text


def build_persona_preview(source: DetectedSource) -> PersonaPreview | None:
    parts: list[str] = []
    files: list[str] = []
    for path in source.persona_files:
        try:
            body = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        files.append(str(path))
        parts.append(f"## {path.name} ({source.source})\n\n{body.strip()}\n")
    if not parts:
        return None
    text = "\n".join(parts)[:_MAX_PERSONA_CHARS]
    return PersonaPreview(
        source=source.source, files=tuple(files), text=text,
        injection_flags=tuple(quarantine.detect_injection(text)),
    )


# ── authorizer seam ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class QueueDecision:
    """Decision-shaped result of the default authorizer (mirrors ``kernel.Decision``)."""

    verdict: str = "queue"
    reason: str = "imported_memory_requires_owner_approval"


def queue_only_authorizer(action) -> QueueDecision:
    """The ``kg.write`` leg: never GRANTs. Every imported fact goes to the owner
    queue (for memory QUEUE means *not written*). Skills never reach it by default:
    :func:`kernel_import_authorizer` sends ``skill.install`` to the real kernel."""
    if getattr(action, "kind", None) == SKILL_INSTALL_KIND:
        return QueueDecision(reason="imported_skill_requires_owner_review")
    return QueueDecision()


def kernel_import_authorizer(
    *, kill_switch_path: Path | None = None, policy=None
) -> Callable[[Any], Any]:
    """The default authorizer, composed by action kind.

    * ``skill.install`` → the real ``kernel.authorize``: for skills QUEUE *writes*
      (quarantined), so the stub's constant QUEUE would let a halted system keep
      rewriting the skills tree. The kill switch is loaded from disk on every
      decision (``data_path("kill_switch.json")`` unless *kill_switch_path*), so a
      halt engaged in the HUD while a long import runs stops the next write. The
      policy (default :class:`AutonomyPolicy`) never DENYs and the ``external``
      origin escalates a GRANT to QUEUE; both land the skill quarantined.
    * everything else (``kg.write``) → :func:`queue_only_authorizer`: a queued
      memory fact is a proposal in the owner's pending store, not a graph write.

    No audit sink is bound: the hub's ``IntentLog`` is a hash-chained whole-file
    JSON store that a second process appending to would fork. Each decision is on
    its report row (``kernel`` / ``kernel_reason``) and in the kernel metrics.
    """

    def _authorize(action):
        if getattr(action, "kind", None) != SKILL_INSTALL_KIND:
            return queue_only_authorizer(action)
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.kernel import authorize
        from agents.core.paths import data_path
        from agents.core.security.capability import KillSwitch

        path = kill_switch_path if kill_switch_path is not None else data_path("kill_switch.json")
        return authorize(
            action,
            kill_switch=KillSwitch(path),
            policy=policy if policy is not None else AutonomyPolicy(),
        )

    return _authorize


def build_kernel_action(fact: MemoryFact):
    """``kernel.Action`` for one fact — the shape a real ``make_action_kernel``
    hook expects. Lazy import keeps the CLI cheap when no kernel is wired."""
    from agents.core.kernel import Action

    return Action(
        kind=KG_WRITE_KIND, agent="import", title=f"import memory fact {fact.predicate}",
        payload=fact.kernel_payload(), scope="global", origin=IMPORT_ORIGIN,
    )


def build_skill_action(payload: dict):
    """``kernel.Action`` for one skill write into the skills tree (``skill.install``).
    Origin ``external``: the kernel escalates a GRANT on it back to QUEUE."""
    from agents.core.kernel import Action

    verb = "re-import" if payload.get("op") == "reimport" else "import"
    return Action(
        kind=SKILL_INSTALL_KIND, agent="import", title=f"{verb} skill {payload.get('name')}",
        payload=dict(payload), scope="global", origin=IMPORT_ORIGIN,
    )


def _verdict_of(decision) -> str:
    verdict = getattr(decision, "verdict", decision)
    value = getattr(verdict, "value", verdict)
    return str(value or "").strip().lower()


# ── the runner ───────────────────────────────────────────────────────────────


class ImportRunner:
    """Plan (dry run) or apply one detected source.

    ``authorizer`` is the kernel seam: ``authorizer(Action) -> Decision``. The
    default (and what the CLI binds) is :func:`kernel_import_authorizer`: the real
    Action Kernel for ``skill.install``, queue-only for ``kg.write``; a HUD route
    can pass its bound kernel. ``kg_writer(fact)`` is only ever called after a
    GRANT. Skill writes cross the seam as ``skill.install``: GRANT or QUEUE both
    land the skill quarantined (``PENDING_REVIEW`` is the owner-review queue for
    skills), anything else writes nothing. ``update_skills`` re-imports skills
    whose source changed since import (or moved inside the install); it needs
    ``skill_backup_dir`` and ``approval_revoker`` (``path -> bool``, e.g.
    ``SkillLoader.revoke_approval``) or the importer refuses the re-import.
    """

    def __init__(
        self,
        source: DetectedSource,
        *,
        authorizer: Callable[[Any], Any] | None = None,
        secret_store=None,
        skills_dir: Path | None = None,
        kg_writer: Callable[[MemoryFact], Any] | None = None,
        pending_store: PendingMemoryStore | ImportedMemoryView | None = None,
        preview_dir: Path | None = None,
        sections: tuple[str, ...] = (*DEFAULT_SECTIONS, "tokens"),
        overwrite_tokens: bool = False,
        update_skills: bool = False,
        skill_backup_dir: Path | None = None,
        approval_revoker: Callable[[Path], bool] | None = None,
        data_root: Path | None = None,
    ) -> None:
        unknown = set(sections) - set(SECTIONS)
        if unknown:
            raise ValueError(f"unknown sections: {sorted(unknown)}")
        self.source = source
        self.authorizer = authorizer or kernel_import_authorizer()
        self.secret_store = secret_store
        self.skills_dir = skills_dir
        self.kg_writer = kg_writer
        self.pending_store = pending_store
        self.preview_dir = preview_dir
        self.sections = tuple(sections)
        self.overwrite_tokens = overwrite_tokens
        self.update_skills = update_skills
        self.skill_backup_dir = skill_backup_dir
        self.approval_revoker = approval_revoker
        #: The profile this import is for. ``mcp`` and ``schedules`` are written to it (the caller holds it:
        #: :func:`import_inactive.exclusive`).
        self.data_root = data_root
        #: What the last read of the memory files left out, as :func:`_left_out` has it.
        self.memory_left_out: list[dict] = []
        self._known_keys: import_inactive.Keys | None = None

    # -- read side (shared by plan and apply; never writes) --

    def memory_facts(self) -> tuple[MemoryFact, ...]:
        facts: dict[str, MemoryFact] = {}
        self.memory_left_out = [_left_out(str(path), why) for path, why in self.source.memory_not_read]
        for path in self.source.memory_files:
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                self.memory_left_out.append(_left_out(str(path), "unreadable"))
                continue
            found, left_out = _read_memory(text, self.source.source, str(path))
            self.memory_left_out += left_out
            for fact in found:
                known = facts.setdefault(fact.fingerprint, fact)
                if known is not fact:
                    known = facts[fact.fingerprint] = replace(known, places=known.places + fact.places)
                if str(path) not in known.origin_file.split("\n"):    # one name per line
                    facts[fact.fingerprint] = replace(known, origin_file=f"{known.origin_file}\n{path}")
        return tuple(facts.values())

    def _importer(self, dry_run: bool) -> SkillImporter | None:
        return SkillImporter(str(self.skills_dir), read_only=dry_run) if self.skills_dir else None

    def _left_behind(self, skill_dir: Path) -> list[str]:
        """The other files of a skill's folder, as a report and its manifest.json name them."""
        names = other_files(skill_dir, MAX_LEFT_NAMES)
        if names and self._known_keys is None:
            self._known_keys = import_inactive.keys_of(self.source)
        return [self._known_keys.label(name, 255) or "a file whose name looks like it holds a key" for name in names]

    async def _skills(self, dry_run: bool) -> list[dict]:
        importer = self._importer(dry_run)
        results = []
        planned: dict[str, str] = {}
        for skill_dir in self.source.skill_dirs:
            if importer is None:
                results.append({"slug": skill_dir.name, "status": "skipped", "reason": "skills_dir_unset"})
                continue
            # Re-detect first, always read-only: would_import / unchanged / changed /
            # skipped / rejected. Only a write that is actually wanted is mediated.
            probe = await importer.import_local_skill(
                skill_dir, self.source.source, dry_run=True, source_root=self.source.root
            )
            wanted = probe["status"] == "would_import" or (
                probe["status"] == "changed" and self.update_skills
            )
            # An install can hold skills in more than one folder: say which one this row is.
            probe["source_dir"] = skill_dir.relative_to(self.source.root).as_posix()
            if first := planned.get(probe["slug"]):
                if dry_run and probe["status"] == "would_import":
                    # The write would find the first skill of this name already there.
                    probe.update(status="skipped", reason="exists")
                    probe.pop("quarantined", None)
                if probe["status"] == "skipped":
                    probe["same_name_as"] = first
            if probe["status"] in _SKILL_COMES:
                planned.setdefault(probe["slug"], probe["source_dir"])
                if names := self._left_behind(skill_dir):
                    probe["left_behind"] = names
            if dry_run or not wanted:
                results.append(probe)
                continue
            result = await self._install_skill(importer, skill_dir, probe)
            if result["status"] not in _SKILL_COMES:      # then all of it stays
                result.pop("left_behind", None)
            elif "left_behind" in probe:
                result["left_behind"] = probe["left_behind"]
            results.append({**result, "source_dir": probe["source_dir"]})
        rescanned: list[dict] = []
        if importer is not None:
            # A record already followed to its new folder is not "removed".
            followed = {row["slug"] for row in results if row.get("moved_from")}
            rescanned = [
                row
                for row in rescan_imported(
                    importer.skills_dir, self.source.source, root=self.source.root
                )
                if row["slug"] not in followed
            ]
        told = {row["source_path"] for row in rescanned}         # imported before: its own row says it
        results += [{"slug": None, "status": "rejected", "reason": f"skill_{why}",
                     "source_dir": path.relative_to(self.source.root).as_posix()}
                    for path, why in self.source.skills_not_read if str(path / "SKILL.md") not in told]
        return results + rescanned

    async def _install_skill(self, importer: SkillImporter, skill_dir: Path, probe: dict) -> dict:
        """One skill write, after crossing ``skill.install`` (contract, then authorizer)."""
        op = "reimport" if probe["status"] == "changed" else "import"
        if op == "reimport" and (self.skill_backup_dir is None or self.approval_revoker is None):
            # Refused before the kernel is asked: a re-import that could not keep the
            # old copy or revoke the old approval is never proposed at all.
            missing = "backup_dir_unset" if self.skill_backup_dir is None else "approval_revoker_unset"
            return {**probe, "status": "rejected", "reason": missing}
        payload = skill_import_payload(probe, self.source.source, op)
        denial = contract_denial(
            SKILL_IMPORT_CONTRACT.evaluate({"kind": SKILL_INSTALL_KIND, **payload})
        )
        if denial:
            return {**probe, "status": "denied", "reason": denial}
        try:
            decision = self.authorizer(build_skill_action(payload))
        except Exception:
            return {**probe, "status": "denied", "reason": "authorizer_error"}
        verdict = _verdict_of(decision)
        reason = str(getattr(decision, "reason", "") or "")
        if verdict not in ("grant", "queue"):
            return {**probe, "status": "denied", "reason": reason or verdict or "denied"}
        # GRANT or QUEUE: the skill lands quarantined either way; the grant is bound
        # to the probed bytes (a source edited since is refused, not written).
        result = await importer.import_local_skill(
            skill_dir,
            self.source.source,
            overwrite=op == "reimport",
            expected_sha256=probe["sha256"],
            backup_dir=self.skill_backup_dir,
            revoke_approval=self.approval_revoker,
            source_root=self.source.root,
            left_behind=tuple(probe.get("left_behind") or ()),
        )
        result.update(kernel=verdict, kernel_reason=reason)
        return result

    def _persona(self, dry_run: bool) -> dict | None:
        preview = build_persona_preview(self.source)
        if preview is None:
            return None
        info = preview.as_dict()
        if dry_run or self.preview_dir is None:
            info["status"] = "would_preview" if dry_run else "skipped"
            info["reason"] = "" if dry_run else "preview_dir_unset"
            return info
        target = Path(self.preview_dir) / self.source.source / "persona_preview.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(preview.render(), encoding="utf-8")
        info.update(status="previewed", reason="", path=str(target))
        return info

    def _memory(self, dry_run: bool) -> list[dict]:
        out = []
        for fact in self.memory_facts():
            row = {"fingerprint": fact.fingerprint, "predicate": fact.predicate,
                   "tainted": True, "kind": KG_WRITE_KIND,
                   "places": [{"file": file, "line": line} for file, line in fact.places]}
            denial = contract_denial(
                MEMORY_IMPORT_CONTRACT.evaluate({"kind": KG_WRITE_KIND, **fact.kernel_payload()})
            )
            if denial:
                row.update(status="denied", reason=denial)
            elif dry_run:
                known = self.pending_store.status(fact.fingerprint) if self.pending_store is not None else None
                row.update(status=f"already_{known}" if known else "would_queue", reason="")
            else:
                row.update(self._mediate(fact))
            out.append(row)
        return out

    def _mediate(self, fact: MemoryFact) -> dict:
        decision = self.authorizer(build_kernel_action(fact))
        verdict = _verdict_of(decision)
        reason = str(getattr(decision, "reason", "") or "")
        if verdict == "grant":
            if self.kg_writer is None:
                return self._queue(fact, "granted_but_no_kg_writer")
            self.kg_writer(fact)
            return {"status": "written", "reason": reason}
        if verdict == "queue":
            return self._queue(fact, reason)
        return {"status": "denied", "reason": reason or verdict or "denied"}

    def _queue(self, fact: MemoryFact, reason: str) -> dict:
        if self.pending_store is None:
            return {"status": "skipped", "reason": "pending_store_unset"}
        queued = self.pending_store.enqueue(fact)
        return {"status": "queued" if queued else f"already_{self.pending_store.status(fact.fingerprint)}",
                "reason": reason}

    def _tokens(self, dry_run: bool) -> list[dict]:
        out = []
        for token in collect_tokens(self.source):
            row = token.as_dict()
            if self.secret_store is not None and token.name in self.secret_store and not self.overwrite_tokens:
                row.update(status="skipped", reason="exists")
            elif dry_run:
                row.update(status="would_store", reason="")
            elif self.secret_store is None:
                row.update(status="skipped", reason="secret_store_unavailable")
            else:
                self.secret_store.set(token.name, token.value)
                row.update(status="stored", reason="")
            out.append(row)
        return out

    async def _run(self, dry_run: bool) -> dict:
        report: dict = {"source": self.source.as_dict(), "dry_run": dry_run, "sections": {},
                        "destination": str(self.data_root) if self.data_root else None}
        if "skills" in self.sections:
            report["sections"]["skills"] = await self._skills(dry_run)
        if "persona" in self.sections:
            report["sections"]["persona"] = self._persona(dry_run)
        if "memory" in self.sections:
            report["sections"]["memory"] = self._memory(dry_run)
            report["memory_left_out"] = self.memory_left_out
        if "tokens" in self.sections:
            report["sections"]["tokens"] = self._tokens(dry_run)
        else:
            report["tokens_left_behind"] = {
                "count": len(collect_tokens(self.source)), "include_with": with_tokens(self.sections),
            }
        if import_inactive.wanted(self.sections):
            if self.data_root is None:
                raise ValueError("mcp and schedules need the profile's data root")
            report["sections"].update(await asyncio.to_thread(
                import_inactive.run, self.source, self.data_root, self.sections, apply=not dry_run))
        else:
            report["inactive_left_behind"] = import_inactive.count(self.source)
        return report

    async def plan(self) -> dict:
        """Dry run: the full report with ``would_*`` statuses and zero writes."""
        return await self._run(dry_run=True)

    async def apply(self) -> dict:
        return await self._run(dry_run=False)


# ── Post-migration source cleanup (`claw cleanup` analogue, H012) ────────────


def _safe_within_install(target: Path, install_root_dir: Path) -> bool:
    """True only when *target* and every ancestor up to *install_root_dir* are non-symlinks
    and resolve strictly inside *install_root_dir*."""
    try:
        resolved_root = install_root_dir.resolve(strict=True)
        rel = target.relative_to(install_root_dir)
        if not rel.parts:
            return False
        target.resolve(strict=True).relative_to(resolved_root)
        cur = install_root_dir
        for part in ("", *rel.parts):
            cur /= part
            if part == ".." or cur.is_symlink() or cur.is_junction():
                return False
        return install_root_dir.is_dir()
    except (OSError, ValueError):
        return False


def _copy_file_restricted(src: Path, dst: Path) -> None:
    from agents.core.persistence.private_file import atomic_private_write

    dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    def write(stage: Path) -> None:
        with src.open("rb") as source, stage.open("wb") as backup:
            shutil.copyfileobj(source, backup)
            backup.flush()
            os.fsync(backup.fileno())

    atomic_private_write(dst, write, exclusive=True)


def _file_stamp(path: Path) -> tuple[int, ...]:
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _archive_members(path: Path, root: Path) -> tuple[dict[Path, tuple[int, ...]], list[Path]]:
    files = {}
    directories = []
    pending = [path]
    while pending:
        child = pending.pop()
        if not _safe_within_install(child, root):
            raise ValueError("unsafe_path")
        if child.is_file():
            files[child] = _file_stamp(child)
        elif child.is_dir():
            directories.append(child)
            pending.extend(child.iterdir())
        else:
            raise ValueError("unsafe_path")
    return files, directories


def cleanup_source(
    source: DetectedSource,
    *,
    dry_run: bool = True,
    confirm: bool = False,
    archive_dir: Path | None = None,
) -> dict[str, Any]:
    """Post-migration cleanup for a foreign install (H012 `claw cleanup` analogue).

    - **Dry-run first by default** (``dry_run=True``): lists every migrated artefact with
      ``status="would_archive"`` and modifies zero bytes on disk.
    - **Confirmation required**: ``dry_run=False`` without ``confirm=True`` refuses
      (``ok=False, reason="confirm_required"``) with zero writes.
    - **Targeted & recoverable**: archives migrated files and skill directories into
      a fresh private backup below ``<archive_dir>/<source>``. Cleanup starts once
      every file has been archived and the originals still match the inventory.
    """
    from agents.core.paths import data_path

    candidates: list[tuple[str, Path]] = []
    for p in source.persona_files:
        candidates.append(("persona", p))
    for p in source.memory_files:
        candidates.append(("memory", p))
    for p in source.token_files:
        candidates.append(("tokens", p))
    for p in source.skill_dirs:
        candidates.append(("skills", p))

    if not dry_run and not confirm:
        return {
            "ok": False,
            "reason": "confirm_required",
            "source": source.source,
            "root": str(source.root),
            "dry_run": False,
            "archive_dir": None,
            "items": [
                {"section": sec, "path": str(p), "status": "skipped", "reason": "confirm_required"}
                for sec, p in candidates
            ],
        }

    base_archive = Path(archive_dir) if archive_dir is not None else data_path("imports", "cleanup_backups")
    if any(p.is_symlink() or p.is_junction() for p in (base_archive, *base_archive.parents, base_archive / source.source)):
        return {
            "ok": False,
            "reason": "symlinked_archive_dir",
            "source": source.source,
            "root": str(source.root),
            "dry_run": dry_run,
            "archive_dir": None,
            "items": [],
        }

    parent = base_archive / source.source
    items: list[dict[str, Any]] = []
    files = {}
    directories = set()
    for section, path in candidates:
        item = {"section": section, "path": str(path)}
        items.append(item)
        if not _safe_within_install(path, source.root):
            item.update(status="refused", reason="unsafe_path")
            continue
        if path.is_dir() and parent.resolve().is_relative_to(path.resolve()):
            item.update(status="refused", reason="archive_inside_source")
            continue
        try:
            members, folders = _archive_members(path, source.root)
        except (OSError, ValueError):
            item.update(status="refused", reason="unsafe_path")
            continue
        if not members:
            item.update(status="skipped", reason="empty_dir")
            continue
        files.update(members)
        directories.update(folders)
        item["status"] = "would_archive" if dry_run else "pending"

    report = {"ok": False, "source": source.source, "root": str(source.root),
              "dry_run": dry_run, "archive_dir": None, "items": items}
    if any(item["status"] == "refused" for item in items):
        return {**report, "reason": "unsafe_cleanup"}
    if dry_run or not files:
        return {**report, "ok": True}

    phase = "archive_failed"
    try:
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        dest_root = Path(tempfile.mkdtemp(prefix=stamp + "-", dir=parent))
        report["archive_dir"] = str(dest_root)
        for directory in sorted(directories, key=lambda d: len(d.parts)):
            (dest_root / directory.relative_to(source.root)).mkdir(parents=True, exist_ok=True, mode=0o700)
        for path, original in files.items():
            if not _safe_within_install(path, source.root) or _file_stamp(path) != original:
                return {**report, "reason": "source_changed"}
            _copy_file_restricted(path, dest_root / path.relative_to(source.root))
        # Complete every backup before removing the first original.
        if any(not _safe_within_install(path, source.root) or _file_stamp(path) != original
               for path, original in files.items()):
            return {**report, "reason": "source_changed"}
        for item in items:
            if item["status"] == "pending":
                item.update(status="archived", archived_to=str(dest_root / Path(item["path"]).relative_to(source.root)))
        phase = "cleanup_incomplete"
        for path, original in files.items():
            if not _safe_within_install(path, source.root) or _file_stamp(path) != original:
                return {**report, "reason": "source_changed"}
            path.unlink()
        for directory in sorted(directories, key=lambda d: len(d.parts), reverse=True):
            if not _safe_within_install(directory, source.root):
                return {**report, "reason": "source_changed"}
            directory.rmdir()  # A newly arrived file stays in place.
    except OSError:
        return {**report, "reason": phase}
    for item in items:
        if item["status"] == "archived":
            item["status"] = "archived_and_removed"
    return {**report, "ok": True}


# ── CLI ──────────────────────────────────────────────────────────────────────


def _default_skills_dir() -> Path:
    from agents.core.paths import app_root, user_skills_dir

    return user_skills_dir() or (app_root() / "skills")


def with_tokens(sections) -> str:
    """The ``--only`` that adds the tokens to *sections*."""
    return "--only " + ",".join([*(s for s in sections if s != "tokens"), "tokens"])


def tokens_left_line(reports: list[dict]) -> str:
    """One line on the tokens the person did not name, or "" when there are none."""
    left = [(r["source"]["source"], r["tokens_left_behind"]) for r in reports if "tokens_left_behind" in r]
    left = [(name, row) for name, row in left if row["count"]]
    if not left:
        return ""
    total = sum(row["count"] for _name, row in left)
    found = ", ".join(f"{name} {row['count']}" for name, row in left)
    return (f"  ({total} token{'' if total == 1 else 's'} left behind, not copied: {found}. To include them, "
            f"run the same command with {left[0][1]['include_with']})")


_MEMORY_WORDS = {
    "injection_detected": "it reads like an instruction to an assistant",
    "too_long": f"it is longer than the {_MAX_OBJECT_CHARS} characters of a fact",
    "too_many": f"at most {_MAX_FACTS_PER_FILE} facts are read from a file",
    "code_block": "a code block is not read as facts",
    "unreadable": "it could not be read as text",
    "linked": "it is a link, and a link is not followed",
    "too_large": "the file is too large to read",
}


def memory_reason(code: str) -> str:
    """Why a memory line or file is left out, in words."""
    return _MEMORY_WORDS.get(code, code.replace("_", " "))


def lines_said(item: dict) -> str:
    """Which lines an entry of ``memory_left_out`` is about, or "" for the whole file."""
    if item["line"] is None:
        return ""
    if item["line"] == item["last_line"]:
        return f"line {item['line']}"
    return f"lines {item['line']} to {item['last_line']}"


def _shown(text: Any) -> str:
    """*text* from the other installation as one line of a terminal, without a key in it."""
    return import_inactive.Keys().label(text, 1000) or "(not shown: it looks like it holds a key)"


def _shown_path(path: str, root: str = "") -> str:
    """*path* the same way, name by name. *root*, which a report prints anyway, is left as it is."""
    inside = path.removeprefix(root) if root else path
    return path[:len(path) - len(inside)] + "".join(part if part in ("", "/", "\\") else _shown(part)
                                                      for part in re.split(r"([/\\])", inside))


def memory_lines(reports: list[dict]) -> list[str]:
    """What a person has to know about the imported facts beyond their counts."""
    out = []
    for report in reports:
        root = report["source"]["root"]
        for item in report.get("memory_left_out") or []:
            where = lines_said(item)
            out.append(f"  memory {f'{where} of ' if where else 'file '}{_shown_path(item['file'], root)}: not imported "
                       f"({memory_reason(item['reason'])})")
        for row in report["sections"].get("memory") or []:
            if row.get("status") == "denied":
                out += [f"  memory line {place['line']} of {_shown_path(place['file'], root)}: not imported "
                        f"({_shown(memory_reason(row['reason']))})" for place in row["places"]]
    waiting = sum(row.get("status") in ("queued", "already_pending")
                  for report in reports for row in report["sections"].get("memory") or [])
    if waiting:
        out.append(f"  ({waiting} imported fact{' waits' if waiting == 1 else 's wait'} for you and "
                   f"{'is' if waiting == 1 else 'are'} not in memory yet. With the hub running, decide each in "
                   "Memory → Long-Term Memory, or with `nerva memory pending` for the same profile)")
    return out


def overwrite_needs_tokens(sections) -> str:
    """Why ``--overwrite-tokens`` is refused for *sections*, or ""."""
    if "tokens" in sections:
        return ""
    return f"--overwrite-tokens replaces saved tokens, so name them too: {with_tokens(sections)}"


def cleanup_token_line(reports: list[dict]) -> str:
    """What a cleanup preview says about token files, or "" when it found none."""
    if not any(item["section"] == "tokens" for rep in reports for item in rep["items"]):
        return ""
    return ("  (token files go to the archive, not into Nerva. To keep their tokens in Nerva, first run "
            "the import with --only tokens and the same --from and --home)")


def _summary_line(section: str, rows) -> str:
    if rows is None:
        return f"  {section:8s} —"
    if isinstance(rows, dict):
        rows = [rows]
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.get("status", "?")] = counts.get(row.get("status", "?"), 0) + 1
    body = ", ".join(f"{n} {status}" for status, n in sorted(counts.items())) or "nothing found"
    return f"  {section:8s} {body}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nerva import", description=__doc__.split("\n\n")[0])
    parser.add_argument("--from", dest="source", default="all",
                        choices=(*MIGRATION_SOURCES, "all"))
    parser.add_argument("--home", default=None, help="home directory holding the installs (default ~)")
    parser.add_argument("--apply", action="store_true", help="write (default: dry run)")
    parser.add_argument("--only", default=",".join(DEFAULT_SECTIONS),
                        help=ONLY_HELP)
    parser.add_argument("--skills-dir", default=None)
    parser.add_argument("--overwrite-tokens", action="store_true")
    parser.add_argument(
        "--update", action="store_true",
        help="re-import skills whose source changed since import (needs --apply: the "
             "current copy is backed up, the skill is re-quarantined and its approval revoked)",
    )
    parser.add_argument(
        "--cleanup", action="store_true",
        help="post-migration source cleanup (dry-run by default; combine with --apply --confirm "
             "to archive and remove migrated source files)",
    )
    parser.add_argument(
        "--confirm", action="store_true",
        help="explicitly confirm destructive source cleanup when combined with --cleanup --apply",
    )
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    parser.add_argument("--preview-hermes", action="store_true",
                        help="read-only six-category inventory of an explicit Hermes root")
    parser.add_argument("--source-root", help="existing Hermes profile directory for --preview-hermes")
    parser.add_argument("--destination-root", help="existing Nerva root for --preview-hermes")
    return parser


def _plain_kind(path: Path) -> str:
    """Classify without following a link, junction, or reparse point."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    if stat.S_ISLNK(info.st_mode) or (os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return "linked"
    if stat.S_ISDIR(info.st_mode):
        return "dir"
    return "file" if stat.S_ISREG(info.st_mode) else "unsupported"


def _plain_file(root: Path, relative: str, *, max_bytes: int = 1024 * 1024) -> str:
    current = root
    parts = Path(relative).parts
    for part in parts[:-1]:
        current = current / part
        kind = _plain_kind(current)
        if kind != "dir":
            return "not_directory" if kind == "file" else kind
    current = current / parts[-1]
    kind = _plain_kind(current)
    if kind != "file":
        return kind
    try:
        return "file" if current.stat(follow_symlinks=False).st_size <= max_bytes else "oversized"
    except OSError:
        return "unreadable"


def _preview_root(path: Path) -> Path:
    raw = str(path)
    if (not path.is_absolute() or raw.startswith(("\\\\", "//")) or
            ".." in path.parts or (os.name == "nt" and any(
                part.endswith((".", " ")) for part in path.parts[1:]))):
        raise ValueError("choose an absolute local directory without parent traversal")
    root = Path(os.path.abspath(path))
    if any(_plain_kind(part) != "dir" for part in (*reversed(root.parents), root)):
        raise ValueError("source and destination must be existing, plain directories")
    return root


def _preview_bytes(root: Path, relative: str, limit: int) -> bytearray:
    """Use the file browser's root-relative no-follow opener, then bound one read."""
    from agents.core.file_browser import FileBrowserError, Root, _open_file

    try:
        fd, opened = _open_file(Root("preview", root, "preview"), Path(relative).parts)
    except FileBrowserError as exc:
        raise ValueError("unreadable") from exc
    try:
        if opened.st_size > limit:
            raise ValueError("oversized")
        data = bytearray()
        while len(data) <= limit:
            block = os.read(fd, min(65536, limit + 1 - len(data)))
            if not block:
                break
            data.extend(block)
        after = os.fstat(fd)
        if (len(data) != opened.st_size or len(data) > limit or
                after.st_size != opened.st_size or abs(after.st_mtime - opened.st_mtime) > 0.000001):
            raise ValueError("changed_or_oversized")
        return data
    finally:
        os.close(fd)


def preview_hermes(source: Path, destination: Path) -> dict:
    """Inventory metadata only; use offline copies if another process may mutate them."""
    source, destination = _preview_root(source), _preview_root(destination)
    categories = {name: {"found": 0, "previewable": 0, "skipped": 0,
                         "unsupported": 0, "conflicts": 0, "truncated": False, "reasons": {}}
                  for name in ("persona", "memory", "skills", "conversations", "mcp", "schedules")}

    def record(name: str, result: str, *, conflict: bool = False) -> None:
        row = categories[name]
        if result == "missing":
            return
        row["found"] += 1
        row["previewable" if result == "ok" else
            "skipped" if result in ("linked", "unreadable", "oversized") else "unsupported"] += 1
        row["conflicts"] += int(result == "ok" and conflict)
        if result != "ok":
            row["reasons"][result] = row["reasons"].get(result, 0) + 1

    for name, files in (("persona", ("SOUL.md", "memories/USER.md")),
                        ("memory", ("memories/MEMORY.md",))):
        for relative in files:
            kind = _plain_file(source, relative)
            record(name, "ok" if kind == "file" else kind)

    skills_root = source / "skills"
    destination_skills_kind = _plain_kind(destination / "skills")
    if _plain_kind(skills_root) == "dir":
        stack = [(skills_root, 0)]
        scanned = 0
        seen_names: set[str] = set()
        while stack and categories["skills"]["found"] < 500 and scanned < 2000:
            directory, depth = stack.pop()
            try:
                children = os.scandir(directory)
            except OSError:
                record("skills", "unreadable")
                continue
            with children:
                for child in children:
                    scanned += 1
                    if scanned > 2000 or categories["skills"]["found"] >= 500:
                        categories["skills"]["truncated"] = True
                        break
                    kind = _plain_kind(Path(child.path))
                    if kind == "linked":
                        record("skills", "linked")
                    elif kind == "dir":
                        manifest = _plain_file(Path(child.path), "SKILL.md", max_bytes=256 * 1024)
                        if manifest != "missing":
                            key = child.name.casefold()
                            conflict = key in seen_names or destination_skills_kind not in ("missing", "dir")
                            if destination_skills_kind == "dir":
                                conflict |= _plain_kind(destination / "skills" / child.name) != "missing"
                            seen_names.add(key)
                            record("skills", "ok" if manifest == "file" else manifest, conflict=conflict)
                        elif depth < 2:
                            stack.append((Path(child.path), depth + 1))
                        else:
                            categories["skills"]["truncated"] = True
        if stack:
            categories["skills"]["truncated"] = True
    elif _plain_kind(skills_root) != "missing":
        record("skills", _plain_kind(skills_root))

    db_kind = _plain_file(source, "state.db", max_bytes=128 * 1024 * 1024)
    if db_kind == "file" and any(_plain_kind(source / f"state.db{suffix}") != "missing"
                                 for suffix in ("-wal", "-journal")):
        record("conversations", "journal_present")
    elif db_kind == "file":
        try:
            raw = _preview_bytes(source, "state.db", 128 * 1024 * 1024)
            # A complete backup can retain WAL mode without a journal. Only change
            # the in-memory header as documented at sqlite.org/c3ref/deserialize.html.
            if raw.startswith(b"SQLite format 3\0") and raw[18:20] == b"\x02\x02":
                raw[18:20] = b"\x01\x01"
            with contextlib.closing(sqlite3.connect(":memory:")) as db:
                db.deserialize(raw)
                db.execute("PRAGMA query_only=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                db.set_progress_handler(lambda: 1, 100000)
                schema = db.execute("SELECT type, sql FROM sqlite_master WHERE name='sessions'").fetchone()
                if schema is None or schema[0] != "table" or not schema[1].upper().startswith("CREATE TABLE"):
                    raise sqlite3.DatabaseError("sessions table unavailable")
                count = db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
            categories["conversations"]["found"] = count
            categories["conversations"]["previewable"] = count
        except (sqlite3.Error, OSError, ValueError):
            record("conversations", "unsupported")
    else:
        record("conversations", db_kind)

    config_kind = _plain_file(source, "config.yaml")
    if config_kind == "file":
        try:
            import yaml
            config = yaml.safe_load(_preview_bytes(source, "config.yaml", 1024 * 1024).decode("utf-8"))
            if config is not None and not isinstance(config, dict):
                record("mcp", "unsupported")
            servers = config.get("mcp_servers") if isinstance(config, dict) else None
            if isinstance(servers, dict):
                for index, value in enumerate(servers.values()):
                    if index >= 5000:
                        categories["mcp"]["truncated"] = True
                        break
                    record("mcp", "ok" if isinstance(value, dict) else "unsupported")
            elif servers is not None:
                record("mcp", "unsupported")
        except (OSError, ValueError, UnicodeError, RecursionError, yaml.YAMLError):
            record("mcp", "unsupported")
    else:
        record("mcp", config_kind)

    jobs_kind = _plain_file(source, "cron/jobs.json")
    if jobs_kind == "file":
        try:
            jobs = json.loads(_preview_bytes(source, "cron/jobs.json", 1024 * 1024).decode("utf-8"))
            jobs = jobs.get("jobs") if isinstance(jobs, dict) else jobs
            if isinstance(jobs, list):
                for index, job in enumerate(jobs):
                    if index >= 5000:
                        categories["schedules"]["truncated"] = True
                        break
                    record("schedules", "ok" if isinstance(job, dict) else "unsupported")
            else:
                record("schedules", "unsupported")
        except (OSError, ValueError, UnicodeError, RecursionError):
            record("schedules", "unsupported")
    else:
        record("schedules", jobs_kind)
    # A refused database is one unreadable input. Its session count is unknown.
    conversations = categories["conversations"]
    sessions = None if conversations["reasons"] else conversations["previewable"]
    return {"mode": "read_only_preview", "source": "hermes", "categories": categories,
            "session_count": sessions,
            "limits": {"skills": 500, "skill_entries": 2000, "skill_depth": 3,
                       "mcp": 5000, "schedules": 5000, "database_bytes": 128 * 1024 * 1024,
                       "text_bytes": 1024 * 1024, "skill_file_bytes": 256 * 1024},
            "conflict_check": "duplicate source skill names and existing destination skill directories only",
            "transferred": 0, "credentials_transferred": 0, "grants_transferred": 0,
            "active_jobs_transferred": 0}


def format_hermes_preview(report: dict) -> str:
    lines = ["Hermes inventory (read only). Nothing was transferred or activated."]
    for name, row in report["categories"].items():
        counts = " ".join(f"{key}={value}" for key, value in row.items() if key != "reasons")
        lines.append(f"  {name:14s} {counts}")
        if row["reasons"]:
            lines.append("    " + ", ".join(f"{key}={count}" for key, count in sorted(row["reasons"].items())))
    lines.append("Conflicts cover " + report["conflict_check"] + ".")
    lines.append("Use a consistent offline copy. A count does not guarantee that an item can be imported.")
    if report["session_count"] is None:
        lines.append("The session count is unknown. The conversation row counts the unavailable database.")
    if not any(row["found"] for row in report["categories"].values()):
        lines.append("No recognized items found. Check that the source is the intended Hermes profile.")
    if "journal_present" in report["categories"]["conversations"]["reasons"]:
        lines.append("Use a complete database backup to count conversations. Keep the original journal intact.")
    return "\n".join(lines)


def _approval_revoker() -> Callable[[Path], bool]:
    """Drop the owner's approval for a re-imported skill from the default registry.

    True means the registry now holds no approval for that path (one was removed,
    or there was none); False means the registry could not be read or written. It
    calls ``SkillApprovalStore.revoke`` directly because ``SkillLoader.revoke_approval``
    folds "nothing to revoke" and "registry corrupt" into the same False, and the
    owner is told only about the second. The re-imported skill is quarantined by its
    ``PENDING_REVIEW`` marker either way.
    """
    from agents.core.skills.approval import SkillApprovalStore

    store = SkillApprovalStore()

    def _revoke(path: Path) -> bool:
        try:
            store.revoke(Path(path))
        except Exception:
            return False
        return True

    return _revoke


def _not_imported(row: dict) -> str:
    """The line that names one skill that stays where it is, and why."""
    code = str(row.get("reason") or row["status"])
    if row["status"] == "denied":
        why = f"refused at skill.install: {_shown(code)}"
    elif row.get("same_name_as"):
        why = f"another skill of this name comes first, in {_shown_path(row['same_name_as'])}"
    else:
        why = code if code == "invalid_skill_md" else _shown(skill_reason(code))      # its problems follow
    # H350 — the reason and every problem, as --json has them (review-H350 F7).
    problems = "; ".join(
        f"{p.get('field')}: {p.get('message')}" + (f" (line {p['line']})" if "line" in p else "")
        for p in row.get("problems") or [] if isinstance(p, dict)
    )
    folder = str(row.get("source_dir") or "")
    name = row.get("slug") or folder.rpartition("/")[2] or "a skill"
    return (f"  ! {_shown(name)}: not imported ({why})" + (f": {_shown(problems)}" if problems else "")
            + (f" [{_shown_path(folder)}]" if folder else ""))


def _skill_notes(rows, *, applied_update: bool, again: str = "--apply --update") -> list[str]:
    """What the counts alone would hide from the owner, one line each. *again* is how this command
    is told to bring a changed skill over."""
    rows = list(rows or [])
    notes: list[str] = []
    for row in rows:
        if names := row.get("left_behind"):
            more = ", and more, listed with --json" if len(names) > _NAMES_SHOWN else ""
            notes.append(f"  skill {_shown(row['slug'])}: only its SKILL.md is imported. Left behind: "
                         f"{', '.join(names[:_NAMES_SHOWN])}{more}")
    changed = [row for row in rows if row.get("status") == "changed"]
    if changed and not applied_update:
        notes.append(
            f"  ({len(changed)} skill(s) changed at the source: {', '.join(_shown(row['slug']) for row in changed)}. "
            f"See the diff with --json; re-run with {again} to re-import them into quarantine)"
        )
        edited = [row["slug"] for row in changed if row.get("local_modified")]
        if edited:
            notes.append(
                f"  (your local edit of {', '.join(edited)} would be replaced by --update; "
                "the current copy is backed up first)"
            )
    moved = [row["slug"] for row in rows if row.get("moved_from")]
    if moved:
        notes.append(f"  (followed to a new folder inside the install: {', '.join(moved)})")
    notes += [f"  ! {_shown(row['slug'])}: {skill_reason(row['status'])}" for row in rows
              if str(row.get("status")).startswith("source_")]
    notes += [_not_imported(row) for row in rows if row.get("status") in ("skipped", "rejected", "denied")]
    for row in rows:
        if row.get("status") != "reimported":
            continue
        if row.get("local_modified"):
            notes.append(
                f"  ! {row['slug']}: your local edit of the imported copy was replaced; "
                f"it is kept at {row.get('backup_path')}"
            )
        if row.get("approval_revoked") is False:
            notes.append(
                f"  ! {row['slug']}: the owner approval could not be revoked (the approval "
                "registry is unreadable); the skill stays quarantined under PENDING_REVIEW"
            )
    return notes


async def _run_command(args, sections: tuple[str, ...]) -> int:
    from agents.core.paths import data_path

    home = Path(args.home) if args.home else None
    try:
        detected = detect_sources(home, None if args.source == "all" else args.source)
    except ValueError as exc:
        print(f"✗ {exc}")
        return 2
    skills_dir = Path(args.skills_dir) if args.skills_dir else _default_skills_dir()
    if "skills" in sections:
        # An install removed wholesale is a source change too: its imported skills
        # are reported source_removed instead of the run claiming nothing is there.
        in_scope = MIGRATION_SOURCES if args.source == "all" else (args.source,)
        present = {item.source for item in detected}
        for name in in_scope:
            if name not in present and rescan_imported(skills_dir, name, home=home):
                detected.append(DetectedSource(source=name, root=install_root(name, home)))
    linked = linked_sources(home, None if args.source == "all" else args.source)
    for _source, root, target in linked:
        print(f"not read: {linked_reason(root, target, command=True)}", file=sys.stderr)
    if not detected:
        print("✗ no Hermes / OpenClaw / Claude Code / Codex install detected" + (" that can be read" if linked else ""))
        return 2

    if getattr(args, "cleanup", False):
        dry = not bool(args.apply)
        confirmed = bool(getattr(args, "confirm", False))
        if not dry and not confirmed:
            if args.json:
                reports = [cleanup_source(src, dry_run=False, confirm=False) for src in detected]
                print(json.dumps(reports, indent=2, ensure_ascii=False))
            else:
                print("✗ cleanup with --apply requires --confirm (run without --apply first to preview)")
            return 2
        cleanup_reports = [
            cleanup_source(src, dry_run=dry, confirm=confirmed)
            for src in detected
        ]
        if args.json:
            print(json.dumps(cleanup_reports, indent=2, ensure_ascii=False))
            return 0 if all(rep["ok"] for rep in cleanup_reports) else 1
        for rep in cleanup_reports:
            mode = rep.get("reason") or ("DRY RUN" if rep["dry_run"] else "CLEANED UP")
            print(f"→ {rep['source']} at {rep['root']} [{mode}]")
            for item in rep["items"]:
                print(f"  {item['section']:8s} {item['status']}  {item['path']}")
            if rep.get("archive_dir"):
                print(f"  archived backup: {rep['archive_dir']}")
        if dry:
            if line := cleanup_token_line(cleanup_reports):
                print(line)
            print("  (nothing removed — re-run with --cleanup --apply --confirm to archive & remove)")
        return 0 if all(rep["ok"] for rep in cleanup_reports) else 1

    if args.overwrite_tokens and (refused := overwrite_needs_tokens(sections)):
        print(refused, file=sys.stderr)
        return 2

    secret_store = None
    pending_store = None
    revoker = None
    if "memory" in sections:
        pending_store = (PendingMemoryStore if args.apply else ImportedMemoryView)(data_path("imports", "imports.db"))
    if "tokens" in sections:
        from agents.core.secrets import DEFAULT_STORE, SecretStore

        if args.apply or DEFAULT_STORE.exists():        # a store that is opened is also made, and a plan makes nothing
            secret_store = SecretStore(DEFAULT_STORE)
    if args.apply and args.update and "skills" in sections:
        revoker = _approval_revoker()
    reports = []
    for source in detected:
        runner = ImportRunner(
            source,
            # skill.install → the real Action Kernel (kill switch honoured, per
            # decision); kg.write → queue-only. Never the constant-QUEUE stub for
            # skills: for them QUEUE is a write.
            authorizer=kernel_import_authorizer(),
            secret_store=secret_store,
            skills_dir=skills_dir,
            pending_store=pending_store,
            preview_dir=data_path("imports") if args.apply else None,
            sections=sections,
            overwrite_tokens=args.overwrite_tokens,
            update_skills=args.update,
            skill_backup_dir=data_path("imports", "skill_backups") if args.apply else None,
            approval_revoker=revoker,
            data_root=data_path("settings.db").parent,
        )
        reports.append(await (runner.apply() if args.apply else runner.plan()))

    code = 1 if import_inactive.failed(reports) else 0
    if args.json:
        print(json.dumps(reports, indent=2, ensure_ascii=False))
        return code
    for report in reports:
        mode = "APPLIED" if args.apply else "DRY RUN"
        print(f"→ {report['source']['source']} at {report['source']['root']} [{mode}]")
        print(f"  into {report['destination']}")
        for section in sections:
            print(_summary_line(section, report["sections"].get(section)))
        for line in _skill_notes(
            report["sections"].get("skills"), applied_update=args.apply and args.update
        ):
            print(line)
    for line in (*memory_lines(reports), *import_inactive.report_lines(reports)):
        print(line)
    for line in filter(None, (tokens_left_line(reports), import_inactive.left_line(reports))):
        print(line)
    if not args.apply:
        print("  (nothing written — re-run with --apply; memory facts still queue for your approval)")
    return code


async def _main_async(args) -> int:
    from agents.core.paths import data_path

    sections = tuple(s.strip() for s in args.only.split(",") if s.strip())
    try:
        writes = sections if args.apply and not args.cleanup else ()
        with import_inactive.exclusive(data_path("settings.db").parent, writes):
            return await _run_command(args, sections)
    except import_inactive.Refused as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.preview_hermes:
        if (not args.source_root or not args.destination_root or args.apply or args.cleanup or
                args.confirm or args.update or args.overwrite_tokens or args.home or args.skills_dir or
                args.only != ",".join(DEFAULT_SECTIONS) or args.source != "hermes"):
            print("Preview needs --from hermes, --source-root and --destination-root without write options.", file=sys.stderr)
            return 2
        try:
            report = preview_hermes(Path(args.source_root), Path(args.destination_root))
        except ValueError as exc:
            print(f"preview refused: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            print(format_hermes_preview(report))
        return 0
    if args.source_root or args.destination_root:
        print("--source-root and --destination-root require --preview-hermes", file=sys.stderr)
        return 2
    return asyncio.run(_main_async(args))


if __name__ == "__main__":
    sys.exit(main())
