"""Read the narrow, approved owner-taught procedure format for step revisions."""

from __future__ import annotations

import re
from pathlib import Path

from agents.core.skill_drift import manifest_hash

from .loader import _writable_skills_dir
from .usage import WRITE_REVIEWED_REPLY

_FOLDER = re.compile(r"procedure_([0-9a-f]{32})\Z")
_STEP = re.compile(r"([1-9][0-9]*)\. (.+)\Z")
_SOURCE_FILE = re.compile(
    r"(?<![A-Za-z0-9_:/.-])"
    r"((?:[A-Za-z0-9_-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8}"
    r"|[A-Za-z0-9_-]+\.(?:md|csv|json|txt|pdf|xlsx|docx|pptx|py|yaml|yml|toml|sql|sh))"
    r"(?![A-Za-z0-9_.-])"
)
_MCP_TOOL = re.compile(r"(?<![A-Za-z0-9_-])mcp__([A-Za-z0-9_]+)__([A-Za-z0-9_]+)(?![A-Za-z0-9_-])")
_BUILTIN_TOOLS = frozenset({
    "file_read", "file_write", "file_edit", "file_patch", "web_search", "web_extract",
    "session_search", "terminal_run", "execute_code", "browser_run", "browser_navigate", "memory_search",
})
_BUILTIN_TOOL_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(" + "|".join(sorted(_BUILTIN_TOOLS)) + r")(?![A-Za-z0-9_-])"
)


def extract_evidence(steps: list[str], *, proposals=None, skill_name: str = "") -> dict:
    """Derive separable revision lineage, source file refs, and advisory runtime dependencies."""
    prior_hashes: list[str] = []
    lister = getattr(proposals, "list", None) if proposals is not None else None
    if callable(lister) and skill_name:
        try:
            for rec in lister("applied"):
                if not isinstance(rec, dict) or rec.get("skill") != skill_name:
                    continue
                orig = rec.get("original_hash")
                if isinstance(orig, str) and re.fullmatch(r"[0-9a-f]{64}", orig) and orig not in prior_hashes:
                    prior_hashes.append(orig)
                    if len(prior_hashes) >= 20:
                        break
        except Exception:
            prior_hashes = []

    sources: set[str] = set()
    tools: set[str] = set()
    mcp_servers: set[str] = set()
    for step in steps:
        if not isinstance(step, str):
            continue
        for match in _SOURCE_FILE.finditer(step):
            candidate_path = match.group(1)
            if ".." not in candidate_path and "://" not in candidate_path and len(candidate_path) <= 128:
                sources.add(candidate_path)
        for match in _MCP_TOOL.finditer(step):
            server, tool_name = match.group(1), match.group(2)
            mcp_servers.add(server)
            tools.add(f"mcp__{server}__{tool_name}")
        for match in _BUILTIN_TOOL_RE.finditer(step):
            tools.add(match.group(1))

    return {
        "prior_hashes": prior_hashes,
        "source_files": sorted(sources)[:20],
        "runtime_dependencies": {
            "required_tools": sorted(tools)[:20],
            "mcp_servers": sorted(mcp_servers)[:20],
        },
    }


def candidate(loader, skill, agent: str) -> bool:
    """Cheap hint for the command catalog; GET/POST perform the source check."""
    # shortcut: a catalog hint can outlive a filesystem change, recheck the source on GET/POST.
    try:
        path = Path(skill.path)
        usage = getattr(loader, "_usage", None)
        return bool(agent != "all" and _FOLDER.fullmatch(path.name) and skill.agents == [agent]
                    and skill.external and not skill.sandboxed and skill.trusted
                    and skill.module is None and not skill.commands_meta
                    and usage is not None
                    and (usage.get(skill.name) or {}).get("write_origin") == WRITE_REVIEWED_REPLY)
    except (TypeError, AttributeError):
        return False


def read(loader, skill, agent: str, *, proposals=None) -> dict | None:
    """Return the current revision surface, or refuse an uncertain skill or filesystem."""
    try:
        path = Path(skill.path)
        root = _writable_skills_dir()
        match = _FOLDER.fullmatch(path.name)
        if (not candidate(loader, skill, agent) or not match or path.is_symlink() or root.is_symlink()
                or path.resolve().parent != root.resolve()
                or loader.catalog_gate(skill, agent)):
            return None
        files = list(path.iterdir())
        if ({item.name for item in files} != {"SKILL.md", "SKILL.sig", "PROCEDURE_REQUEST"}
                or any(item.is_symlink() or not item.is_file() for item in files)):
            return None
        standing = loader.owner_standing(skill)
        if (standing.get("unreadable") or standing.get("bundled")
                or not standing.get("approved") or not standing.get("signed")):
            return None
        snapshot = standing.get("snapshot")
        if snapshot is None or {item.relative_path for item in snapshot.files} != {"SKILL.md", "PROCEDURE_REQUEST"}:
            return None
        raw = snapshot.read_bytes("SKILL.md")
        receipt = snapshot.read_bytes("PROCEDURE_REQUEST")
        receipt_lines = receipt.decode("ascii").splitlines() if receipt is not None else []
        if (raw is None or len(receipt_lines) != 2 or receipt_lines[0] != match.group(1)
                or re.fullmatch(r"[0-9a-f]{64}", receipt_lines[1]) is None):
            return None
        current = raw.decode("utf-8")
        headings = list(re.finditer(r"^## Steps\r?\n", current, re.MULTILINE))
        if len(headings) != 1:
            return None
        prefix = current[:headings[0].end()]
        steps = current[headings[0].end():].splitlines()
        if not 1 <= len(steps) <= 20:
            return None
        parsed = []
        for index, line in enumerate(steps, 1):
            step = _STEP.fullmatch(line)
            if step is None or int(step.group(1)) != index:
                return None
            parsed.append(step.group(2))
        # Keep the exported description bound to these approved bytes, even if the
        # catalog is stale. A nonstandard heading can still be edited in place.
        descriptions = re.findall(r"^> ([^\r\n]*)\r?$", prefix, re.MULTILINE)
        evidence = extract_evidence(parsed, proposals=proposals, skill_name=skill.name)
        return {"skill": skill.name, "description": descriptions[0] if len(descriptions) == 1 else "",
                "steps": parsed, "base_hash": manifest_hash(current),
                **evidence,
                "prefix": prefix, "newline": "\r\n" if prefix.endswith("\r\n") else "\n",
                "current": current}
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError):
        return None
