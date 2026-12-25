"""hermes_catalog.py — Hermes's skill catalog, browsable and installable (Adopt lane, slice 3).

Hermes Agent (MIT, NousResearch/hermes-agent) ships its skills as folders with a
``SKILL.md`` under ``skills/`` and ``optional-skills/``. The Adopt lane vendors the
**instruction-only** ones byte-identical under ``agents/vendor/hermes/<upstream path>``
(``scripts/hermes_vendor.py catalog``), with a sha256 per file in ``MANIFEST.json`` and an
index of every upstream skill in ``SKILLS_CATALOG.json``. Guide: ``docs/hermes/ADOPT_LANE.md``.

Nothing here is a second skills system:

* **Inert until installed.** ``agents/vendor/hermes`` is not a skill root
  (``loader.skill_roots``), so a vendored skill is never discovered, listed to a model or put
  in a prompt. It is data until the owner installs it.
* **Installed through the import path.** :func:`install` checks the vendored bytes against
  the manifest and hands them to ``SkillImporter._save_skill`` — the same call the pinned
  Hermes import (``import_from_hermes``) makes — so the SKILL.md validator, the folder check
  (``exists``), the name-holder check (``name_taken``), the install id and the provenance
  sidecar are the ones every import gets. The sidecar's ``source`` is ``hermes``, as for the
  pinned import, and its provenance says the catalog commit.
* **No more trust than an import.** An installed catalog skill is an external, unsigned
  skill: the prompt catalog and index drop a row whose text is injection-flagged,
  ``skill_view`` serves its text fenced as DATA until the owner vouches for it, and its
  ``required_env`` is declared to the code tool only for a vouched skill
  (``tools.declare_skill_environment``). The injection flags are shown in the listing before
  install, as the local migration's review card shows them.
* **Code comes another way.** A Hermes skill with a script (``.py``, ``.sh``, ``.mjs`` …) is
  ``upstream_only``: the index holds the sha256 of each of its files and not the files. An
  install (:mod:`.catalog_package`) fetches exactly those bytes, scans the whole package and
  leaves it quarantined until the owner approves its files. :func:`install` and :func:`repair`
  here refuse it. A skill with other non-data files and no code (HTML, images) is ``excluded``.

Every skill of the catalog, and every one of the older pin (``hermes_pin_v2.json``), has one
decision with its reason in ``hermes_selection.json`` (H337), three office skills neither lists
included: ``recommended`` (fits a personal
assistant and needs nothing more), ``available`` (the owner may want it) or ``excluded``, which
neither the catalog nor the pinned import installs. The four office skills of
:data:`REFUSED_BY_OWNER` are not taken from Hermes's repository by any other import either.

Frontmatter is never rewritten: the SKILL.md bytes are upstream's, so a Hermes key Nerva
does not map is still in the file (and in ``skill_view``). The index names those keys
(``unmapped_keys``) and the environment-variable names a skill's text mentions without
declaring them (``undeclared_env_mentions``), so the owner sees both before installing.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac
import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

from . import package_scan, source_lock

VENDOR_ROOT = Path(__file__).resolve().parents[2] / "vendor" / "hermes"
INDEX_NAME = "SKILLS_CATALOG.json"
INDEX_FORMAT = "nerva-hermes-skills-catalog/1"
#: The upstream folders that hold skills.
CATALOG_ROOTS = ("skills", "optional-skills")
#: What ``POST /skills/import`` takes as ``source`` for a catalog install.
REQUEST_SOURCE = "hermes-catalog"
#: ``source_catalog`` of an install record: the vendored bytes, or a package with code whose
#: files were fetched at the catalog's commit (:mod:`.catalog_package`).
VENDORED, PACKAGE = "vendored", "package"
CATALOG_INSTALLS = frozenset({VENDORED, PACKAGE})
#: The importer's ``source`` for the installed folder: the same as the pinned Hermes import.
INSTALL_SOURCE = "hermes"
UPSTREAM_REPOSITORY = "NousResearch/hermes-agent"

KIND_INSTRUCTION = "instruction"
KIND_UPSTREAM_ONLY = "upstream_only"
KIND_EXCLUDED = "excluded"

#: Plain data a catalog skill may hold besides its SKILL.md (``hermes_vendor.CATALOG_SUFFIXES``).
DATA_SUFFIXES = frozenset({".md", ".txt", ".yaml", ".yml", ".json"})
DATA_NAMES = frozenset({"LICENSE"})
#: Files that make a skill one that carries code.
EXECUTABLE_SUFFIXES = frozenset({
    ".py", ".pyw", ".sh", ".bash", ".zsh", ".fish", ".ps1", ".bat", ".cmd", ".js", ".mjs", ".cjs",
    ".ts", ".tsx", ".jsx", ".rb", ".pl", ".php", ".lua", ".go", ".rs", ".java", ".jar", ".wasm",
    ".so", ".dylib", ".dll", ".exe", ".bin", ".applescript", ".scpt",
})
EXECUTABLE_NAMES = frozenset({"Makefile", "Dockerfile", "Justfile", "Rakefile"})
#: Upstream's ``.gitattributes`` gives these CRLF in a checkout; git holds, and GitHub serves, LF.
_CRLF_CHECKOUT = frozenset({".ps1", ".bat", ".cmd"})
#: The largest supporting file a catalog skill may carry (the SKILL.md cap is the validator's).
MAX_FILE_BYTES = 256 * 1024
MAX_FILES = 64
#: Folder names reserved for the hub's own records in an installed skill folder.
RESERVED_TOP = frozenset({"SKILL.md", "manifest.json", "SKILL.sig", "PENDING_REVIEW",
                          "EXTERNAL_SOURCE", "OWNER_APPROVED_IN_PROCESS"})
_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PACKAGE_PART = re.compile(r"^(?:[A-Za-z0-9_][A-Za-z0-9._-]{0,126}[A-Za-z0-9_-]|[A-Za-z0-9_]|\.gitignore)$")
_ENV_MENTION = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*_(?:API_KEY|TOKEN|SECRET|KEY|PASSWORD)\b")
_DESCRIPTION_CHARS = 300


class CatalogError(Exception):
    """The catalog cannot be read (missing, malformed, or not what the manifest records)."""


def is_data_file(rel: str) -> bool:
    """Whether a supporting file of a catalog skill is plain data by name."""
    name = PurePosixPath(rel).name
    return name in DATA_NAMES or PurePosixPath(rel).suffix.lower() in DATA_SUFFIXES


def is_executable_file(rel: str) -> bool:
    name = PurePosixPath(rel).name
    return name in EXECUTABLE_NAMES or PurePosixPath(rel).suffix.lower() in EXECUTABLE_SUFFIXES


def _safe_path(rel: str, part_name: re.Pattern[str], reserved: frozenset[str]) -> bool:
    if not isinstance(rel, str) or not rel or "\\" in rel or len(rel) > 512:
        return False
    pure = PurePosixPath(rel)
    if pure.is_absolute() or pure.as_posix() != rel or len(pure.parts) > 5:
        return False
    if any(part in ("", ".", "..") or not part_name.fullmatch(part) for part in pure.parts):
        return False
    # A disk that ignores case reads ``Main.py`` as ``main.py``.
    return not (len(pure.parts) == 1 and pure.name.casefold() in {name.casefold() for name in reserved})


def safe_extra_path(rel: str) -> bool:
    """Whether ``rel`` may be written as a supporting file of an installed skill: a plain
    relative path of safe parts, data by name, not a hub record at the folder's top."""
    return _safe_path(rel, _PART, RESERVED_TOP) and is_data_file(rel)


def safe_package_path(rel: str) -> bool:
    """The same for a file of a package with code, whatever it is by name. A ``main.py`` at the
    top is refused: it is what the loader runs inside the hub, not in the closed container."""
    return _safe_path(rel, _PACKAGE_PART, RESERVED_TOP | {"main.py"}) and "__pycache__" not in rel.casefold()


def is_catalog_file(rel: Any) -> bool:
    """A path an install record of the catalog can name."""
    return isinstance(rel, str) and (rel == "SKILL.md" or safe_extra_path(rel) or safe_package_path(rel))


# ── building the index (scripts/hermes_vendor.py catalog) ───────────────────────

def _frontmatter(text: str) -> dict:
    from .frontmatter import split_frontmatter

    data, _body = split_frontmatter(text, lenient=False)
    return data if isinstance(data, dict) else {}


def _unmapped_keys(fm: dict) -> list[str]:
    """Frontmatter keys Nerva's contract does not read (kept in the file all the same)."""
    from .frontmatter import _HERMES_LIST_KEYS
    from .validate import _KNOWN_KEYS

    out = sorted(str(k) for k in fm if str(k) not in _KNOWN_KEYS)
    meta = fm.get("metadata") if isinstance(fm.get("metadata"), dict) else {}
    out += sorted(f"metadata.{k}" for k in meta if k != "hermes")
    hermes = meta.get("hermes") if isinstance(meta.get("hermes"), dict) else {}
    mapped = {"tags", "category", "upstream_skill", "config", "related_skills", *_HERMES_LIST_KEYS}
    out += sorted(f"metadata.hermes.{k}" for k in hermes if k not in mapped)
    return out


def _entry_metadata(text: str, fm: dict) -> dict:
    from ..security import quarantine
    from . import frontmatter as _fm

    contract = _fm.contract_fields(fm)
    declared = [e["name"] for e in contract["required_environment_variables"]]
    mentioned = sorted(set(_ENV_MENTION.findall(text)) - set(declared))
    return {
        "description": _fm.cap_description(fm.get("description"))[:_DESCRIPTION_CHARS],
        "version": _fm.text(fm.get("version")),
        "license": _fm.joined(fm.get("license")),
        "tags": contract["tags"],
        "platforms": contract["platforms"],
        "required_env": declared,
        "required_credential_files": [c["path"] for c in contract["required_credential_files"]],
        "undeclared_env_mentions": mentioned,
        "unmapped_keys": _unmapped_keys(fm),
        "injection_flags": sorted(set(quarantine.detect_injection_normalized(text))),
    }


def _classify(files: dict[str, bytes], fm: dict, folder: str, text: str | None) -> tuple[str, str]:
    from .validate import validate_skill_md

    if any(is_executable_file(rel) for rel in files):
        return KIND_UPSTREAM_ONLY, "carries_code"
    if any(not is_data_file(rel) for rel in files if rel != "SKILL.md"):
        return KIND_EXCLUDED, "files_outside_data_allowlist"
    if len(files) > MAX_FILES or any(len(b) > MAX_FILE_BYTES for rel, b in files.items() if rel != "SKILL.md"):
        return KIND_EXCLUDED, "file_too_large"
    if text is None:
        return KIND_EXCLUDED, "not_utf8"
    if validate_skill_md(files["SKILL.md"]):
        return KIND_EXCLUDED, "invalid_skill_md"
    if fm.get("name") != folder:
        return KIND_EXCLUDED, "declared_name_differs_from_folder"
    if any(not safe_extra_path(rel) for rel in files if rel != "SKILL.md"):
        return KIND_EXCLUDED, "unsafe_file_path"
    return KIND_INSTRUCTION, ""


def build_index(upstream: Path, commit: str) -> dict:
    """The catalog of every skill folder in an upstream clone, classified. Read-only;
    refuses a linked folder or file (it is listed as excluded, never followed)."""
    upstream = Path(upstream)
    entries: list[dict] = []
    seen: dict[str, str] = {}
    for root in CATALOG_ROOTS:
        base = upstream / root
        if not base.is_dir() or base.is_symlink():
            continue
        for skill_md in sorted(base.rglob("SKILL.md")):
            folder = skill_md.parent
            rel_dir = folder.relative_to(upstream).as_posix()
            linked = any(p.is_symlink() for p in [folder, *folder.rglob("*")]) or any(
                parent.is_symlink() for parent in folder.relative_to(upstream).parents if str(parent) != ".")
            files: dict[str, bytes] = {}
            if not linked:
                for path in sorted(folder.rglob("*")):
                    if path.is_file():
                        data = path.read_bytes()
                        if path.suffix.lower() in _CRLF_CHECKOUT:
                            data = data.replace(b"\r\n", b"\n")
                        files[path.relative_to(folder).as_posix()] = data
            nested = [rel for rel in files if rel != "SKILL.md" and PurePosixPath(rel).name == "SKILL.md"]
            try:
                text = files.get("SKILL.md", b"").decode("utf-8")
            except UnicodeDecodeError:
                text = None
            fm = _frontmatter(text) if text else {}
            category = rel_dir.split("/")[1] if rel_dir.count("/") >= 2 else ""
            entry: dict[str, Any] = {
                "slug": folder.name, "name": str(fm.get("name") or ""), "path": rel_dir,
                "root": root, "category": category,
            }
            if linked:
                kind, reason = KIND_EXCLUDED, "symlink"
            elif nested:
                kind, reason = KIND_EXCLUDED, "nested_skill"
            else:
                kind, reason = _classify(files, fm, folder.name, text)
            if kind == KIND_INSTRUCTION and folder.name in seen:
                kind, reason = KIND_EXCLUDED, f"duplicate_slug_of:{seen[folder.name]}"
            if kind == KIND_INSTRUCTION:
                seen[folder.name] = rel_dir
            entry["kind"], entry["reason"] = kind, reason
            if text is not None:
                entry.update(_entry_metadata(text, fm))
            entry["files"] = [{"path": rel, "sha256": hashlib.sha256(data).hexdigest(),
                               "bytes": len(data), "executable": is_executable_file(rel)}
                              for rel, data in sorted(files.items())]
            entries.append(entry)
    entries.sort(key=lambda e: e["path"])
    counts = {kind: sum(1 for e in entries if e["kind"] == kind)
              for kind in (KIND_INSTRUCTION, KIND_UPSTREAM_ONLY, KIND_EXCLUDED)}
    return {"format": INDEX_FORMAT, "repository": UPSTREAM_REPOSITORY, "commit": commit,
            "counts": counts, "skills": entries}


def dump_index(index: dict) -> str:
    return json.dumps(index, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


# ── reading it (the routes) ──────────────────────────────────────────────────

@dataclass(frozen=True)
class Catalog:
    root: Path
    index: dict
    manifest: dict

    @property
    def commit(self) -> str:
        return str(self.index.get("commit") or "")

    def entry(self, slug: str) -> dict | None:
        for item in self.index.get("skills", []):
            if item.get("slug") == slug and item.get("kind") == KIND_INSTRUCTION:
                return item
        return next((item for item in self.index.get("skills", []) if item.get("slug") == slug), None)


def _read_json(path: Path) -> dict:
    try:
        if path.is_symlink() or not path.is_file():
            raise CatalogError(f"{path.name} is missing")
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CatalogError(f"{path.name} cannot be read") from exc
    if not isinstance(data, dict):
        raise CatalogError(f"{path.name} is not an object")
    return data


@functools.lru_cache(maxsize=4)
def _load_cached(root: str, stamp: tuple) -> Catalog:
    base = Path(root)
    index = _read_json(base / INDEX_NAME)
    manifest = _read_json(base / "MANIFEST.json")
    if index.get("format") != INDEX_FORMAT or not isinstance(index.get("skills"), list):
        raise CatalogError("the catalog index has an unknown format")
    if index.get("commit") != (manifest.get("upstream") or {}).get("commit"):
        raise CatalogError("the catalog index and MANIFEST.json name different commits")
    return Catalog(base, index, manifest)


def load(root: Path | None = None) -> Catalog:
    base = Path(root or VENDOR_ROOT)
    stamps = []
    for name in (INDEX_NAME, "MANIFEST.json"):
        try:
            st = (base / name).stat()
            stamps.append((st.st_mtime_ns, st.st_size))
        except OSError:
            stamps.append(None)
    return _load_cached(str(base), tuple(stamps))


def _installed_hermes(imported: list) -> dict[str, str]:
    """``{folder name: commit}`` of the Hermes imports on disk (any pin)."""
    out: dict[str, str] = {}
    for row in imported or []:
        if isinstance(row, dict) and row.get("source") == INSTALL_SOURCE:
            path = str(row.get("source_path") or "")
            slug = PurePosixPath(path).parent.name if path.endswith("/SKILL.md") else str(row.get("name") or "")
            if slug:
                out[slug] = str(row.get("source_commit") or "")
    return out


#: Nerva's decisions about the library, in the order a listing shows them.
DECISIONS = (RECOMMENDED, AVAILABLE, EXCLUDED) = ("recommended", "available", "excluded")


@functools.cache
def selection() -> dict[str, tuple[str, str]]:
    """``{slug: (decision, why)}`` for every skill of the catalog and of the older pin (H337)."""
    held = json.loads(Path(__file__).with_name("hermes_selection.json").read_text(encoding="utf-8"))
    return {slug: (decision, why) for decision in DECISIONS
            for why, slugs in held[decision].items() for slug in slugs}


def decision(slug: str) -> tuple[str, str]:
    """The decision about *slug* and its reason."""
    return selection().get(slug, (AVAILABLE, ""))


def pin_decision(slug: str) -> tuple[str, str]:
    """:func:`decision` for the older pin's import, which copies a SKILL.md and its references
    only: what carries programs now is not offered there, but from the catalog."""
    decided, why = decision(slug)
    if decided != EXCLUDED and slug in _with_code():
        return EXCLUDED, f"It carries programs, which this import does not copy. Install it from {REQUEST_SOURCE}."
    return decided, why


def _with_code() -> frozenset[str]:
    try:
        rows = load().index.get("skills", [])
    except CatalogError:
        return frozenset()
    return frozenset(str(row.get("slug")) for row in rows if row.get("kind") == KIND_UPSTREAM_ONLY)


#: Never imported from Hermes, at any commit (docs/decisions/2026-09-01-hermes-evaluation-scope-and-
#: anthropic-skill-terms.md): only a new decision of the owner takes one off this list.
REFUSED_BY_OWNER = frozenset({"docx", "pdf", "powerpoint", "xlsx"})
_REFUSED_ADDRESS = re.compile(
    rf"https://(?:raw\.githubusercontent|github)\.com/{UPSTREAM_REPOSITORY}(?:\.git)?/(?:.+/)?"
    rf"(?:{'|'.join(sorted(REFUSED_BY_OWNER))})/[^/?#]+(?:[?#].*)?", re.I)


def refused_by_owner(address: str) -> str:
    """Why no import takes the SKILL.md at ``address`` (what it would download); "" when one may."""
    return decision("docx")[1] if _REFUSED_ADDRESS.fullmatch(unquote(address)) else ""


def listing(imported: list | None = None, root: Path | None = None) -> dict:
    """What the HUD shows: the catalog's counts and one row a skill (no file bytes)."""
    try:
        catalog = load(root)
    except CatalogError as exc:
        return {"available": False, "error": str(exc), "skills": []}
    installed = _installed_hermes(imported or [])
    rows = []
    for item in catalog.index.get("skills", []):
        row = {key: item.get(key) for key in (
            "slug", "name", "path", "root", "category", "kind", "reason", "description", "tags",
            "platforms", "required_env", "required_credential_files", "undeclared_env_mentions",
            "unmapped_keys", "injection_flags")}
        files = item.get("files") or []
        row["files"] = len(files)
        if item.get("kind") == KIND_UPSTREAM_ONLY:
            # What code it carries, by name: the owner sees it before taking the code path.
            row["code_files"] = [f["path"] for f in files if f.get("executable")]
        row["decision"], row["why"] = decision(str(item.get("slug") or ""))
        row["carries_code"] = item.get("kind") == KIND_UPSTREAM_ONLY
        row["installable"] = item.get("kind") != KIND_EXCLUDED and row["decision"] != EXCLUDED
        if item.get("kind") != KIND_EXCLUDED and item.get("slug") in installed:
            row["installed_commit"] = installed[item["slug"]]
        rows.append(row)
    rows.sort(key=lambda row: DECISIONS.index(row["decision"]))
    return {"available": True, "source": REQUEST_SOURCE, "repository": catalog.index.get("repository"),
            "commit": catalog.commit, "counts": catalog.index.get("counts", {}), "skills": rows,
            "decisions": {name: sum(row["decision"] == name for row in rows) for name in DECISIONS}}


# ── installing one (POST /skills/import with source "hermes-catalog") ────────

@dataclass(frozen=True)
class InstallRefusal:
    reason: str
    detail: str = ""
    files: tuple = ()


def verified_files(catalog: Catalog, entry: dict) -> dict[str, bytes]:
    """The vendored bytes of one instruction skill, each checked against the index and
    MANIFEST.json (upstream sha256 == vendored sha256 == index sha256). Raises
    :class:`CatalogError` on any difference, a missing file, a link or a stray path."""
    recorded = {f["path"]: f for f in catalog.manifest.get("files", [])}
    root = catalog.root.resolve()
    out: dict[str, bytes] = {}
    for item in entry.get("files") or []:
        rel = str(item.get("path") or "")
        if rel != "SKILL.md" and not safe_extra_path(rel):
            raise CatalogError(f"unsafe catalog path {rel!r}")
        upstream_rel = f"{entry['path']}/{rel}"
        row = recorded.get(upstream_rel)
        if row is None:
            raise CatalogError(f"{upstream_rel} is not in MANIFEST.json")
        target = catalog.root / upstream_rel
        current = catalog.root
        for part in PurePosixPath(upstream_rel).parts:
            current = current / part
            if current.is_symlink():
                raise CatalogError(f"{upstream_rel} is linked")
        try:
            target.resolve().relative_to(root)
            data = target.read_bytes()
        except (OSError, ValueError) as exc:
            raise CatalogError(f"{upstream_rel} cannot be read") from exc
        digest = hashlib.sha256(data).hexdigest()
        if not (hmac.compare_digest(digest, str(row.get("vendored_sha256")))
                and hmac.compare_digest(digest, str(row.get("upstream_sha256")))
                and hmac.compare_digest(digest, str(item.get("sha256")))
                and not row.get("rules_applied")):
            raise CatalogError(f"{upstream_rel} differs from MANIFEST.json")
        out[rel] = data
    if "SKILL.md" not in out:
        raise CatalogError("the catalog entry has no SKILL.md")
    return out


def provenance(catalog: Catalog, entry: dict, files: dict[str, bytes]) -> dict:
    commit = catalog.commit
    return {
        "source_repository": UPSTREAM_REPOSITORY,
        "source_commit": commit,
        "source_path": f"{entry['path']}/SKILL.md",
        "content_sha256": hashlib.sha256(files["SKILL.md"]).hexdigest(),
        "source_catalog": VENDORED,
        "provenance": f"imported from Hermes @{commit[:8]}",
        "source_files": [{"path": rel, "sha256": hashlib.sha256(data).hexdigest()}
                         for rel, data in sorted(files.items())],
    }


async def install(importer, slug: str, *, root: Path | None = None) -> tuple[bool, InstallRefusal | None]:
    """Install one catalog skill through ``importer._save_skill``. ``(True, None)`` when it
    was written; ``(False, refusal)`` when the catalog refused it before the importer ran
    (``not_found``, ``upstream_only``, ``excluded``, ``local_edits``, ``not_plain``, ``catalog_unavailable``); ``(False,
    None)`` when the importer refused it — ``importer.outcome()`` then says why
    (``exists``, ``name_taken``, ``invalid_skill_md``), exactly as for any import."""
    from .importer import _safe_slug

    clean = _safe_slug(slug)
    if clean is None:
        return False, InstallRefusal("not_found")
    try:
        catalog = load(root)
    except CatalogError as exc:
        return False, InstallRefusal("catalog_unavailable", str(exc))
    entry, refused = _offered(catalog.entry(clean))
    if refused is not None:
        return False, refused
    try:
        files = verified_files(catalog, entry)
    except CatalogError as exc:
        return False, InstallRefusal("catalog_unavailable", str(exc))
    target = Path(importer.skills_dir) / clean
    refused = await asyncio.to_thread(_may_not_move, target, catalog)
    if refused is not None:
        return False, refused
    record = catalog_record(target, entry)
    if record is not None:
        # The importer updates its own earlier import in place: not over the owner's files.
        edited = file_state(target, record)["edited"]
        odd = _not_plain(target, [*files, *edited])
        if odd:
            return False, InstallRefusal("not_plain", "what is there cannot be replaced by a file", tuple(odd))
        mine = sorted({*edited, *_in_the_way(target, record, files)})
        if mine:
            return False, InstallRefusal("local_edits", "the installed files were edited", tuple(mine))
    raw = files["SKILL.md"]
    extras = {rel: data for rel, data in files.items() if rel != "SKILL.md"}
    ok = await importer._save_skill(
        clean, INSTALL_SOURCE, skill_md_text=raw.decode("utf-8"), skill_md_bytes=raw,
        provenance=provenance(catalog, entry, files), extra_files=extras,
        trust=package_scan.BUILTIN,
    )
    return bool(ok), None


def _may_not_move(target: Path, catalog: Catalog, *, force: bool = False) -> InstallRefusal | None:
    """H024 — why ``target`` may not move to the catalog's commit: the owner opted that skill
    out of updates (or the list of those choices cannot be read), or its install record is not
    the one the hub locked (H335, ``source_lock``). None when it may. At that commit already a
    write is a repair and not an update: only a record another program changed refuses it, since
    the record alone says which commit it is."""
    from .pinned_update import UpdateRefused, refuse_opted_out

    if not target.is_dir():
        return None
    try:
        data = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None                       # no install record: the importer refuses that folder
    ours = isinstance(data, dict) and bool(data.get("source_catalog"))
    current = ours and data.get("source_commit") == catalog.commit
    if not current:
        try:
            refuse_opted_out(target)
        except UpdateRefused as exc:
            return InstallRefusal(exc.reason, exc.message)
    # The importer writes over any folder with the catalog's label, so one that lost the mark
    # of a catalog install is asked about as well.
    if ours or (isinstance(data, dict) and data.get("source") == INSTALL_SOURCE):
        refused = source_lock.refusal(target, data, force=force or current or not ours)
        if refused is not None:
            return InstallRefusal(*refused)
    return None


# ── the owner's surface (H336): resolve, browse, install, repair ─────────────
#
# Hermes: ``hermes skills browse --source official`` (at most 100 results a source),
# ``hermes skills install official/<category>/<skill>`` and ``hermes skills repair-official
# <skill> --restore``. Nerva's owner route ``POST /api/skills/catalog/install`` (admin, no
# DEV_MODE: the catalog is byte-verified, instruction-only and pinned) and ``nerva skills
# catalog`` reach the functions below. Every other import source stays DEV_MODE-only.

#: Hermes caps a browse at 100 results a source; ``nerva skills catalog`` does the same.
BROWSE_LIMIT = 100
#: Where a forced repair keeps the owner's edited files (outside every skill root).
REPAIR_BACKUP_PARTS = ("skills", "catalog-repair-backups")
_IDENT_PREFIXES = ("official/", "hermes/", f"{REQUEST_SOURCE}/")


def resolve(catalog: Catalog, ident: str) -> dict | None:
    """The catalog row ``ident`` names: a slug (``agentmail``), ``<category>/<skill>``
    (``email/agentmail``), the upstream path (``optional-skills/email/agentmail``) or
    Hermes's identifier (``official/email/agentmail``). None when nothing matches."""
    text = str(ident or "").strip().strip("/")
    if not text or len(text) > 300 or "\\" in text or ".." in text.split("/"):
        return None
    for prefix in _IDENT_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    if "/" not in text:
        return catalog.entry(text)
    found = [item for item in catalog.index.get("skills", []) if text in (
        item.get("path"), str(item.get("path") or "").split("/", 1)[-1],
        f"{item.get('category')}/{item.get('slug')}")]
    found.sort(key=lambda item: item.get("kind") != KIND_INSTRUCTION)
    return found[0] if found else None


def shown_kind(row: dict) -> str:
    """The row's kind as the owner meets it: a skill that is left out counts as excluded."""
    return KIND_EXCLUDED if row.get("installable") is False else str(row.get("kind") or "")


def browse(rows: list, *, search: str = "", category: str = "", kind: str = "", decided: str = "",
           limit: int = BROWSE_LIMIT) -> tuple[list, int]:
    """``(shown, matched)``: the listing rows matching ``search`` (in slug, name, category,
    description or tags, any case), ``category``, ``kind`` and ``decided``, at most ``limit`` of them
    (clamped to 1..``BROWSE_LIMIT``, as Hermes clamps a browse page)."""
    limit = max(1, min(int(limit or BROWSE_LIMIT), BROWSE_LIMIT))
    needle = str(search or "").strip().casefold()
    cat = str(category or "").strip().casefold()
    matched = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if cat and str(row.get("category") or "").casefold() != cat:
            continue
        if (kind and shown_kind(row) != kind) or (decided and row.get("decision") != decided):
            continue
        if needle:
            tags = row.get("tags") if isinstance(row.get("tags"), list) else []
            hay = [row.get("slug"), row.get("name"), row.get("category"), row.get("description"), *tags]
            if not any(needle in str(v or "").casefold() for v in hay):
                continue
        matched.append(row)
    return matched[:limit], len(matched)


def _offered(entry: dict | None, *, held: bool = False) -> tuple[dict | None, InstallRefusal | None]:
    """The entry when it may be written. ``held``: a catalog install of it is on disk already, and a
    decision made later to leave it out does not take its repair away."""
    if entry is None:
        return None, InstallRefusal("not_found")
    decided, why = decision(str(entry.get("slug") or ""))
    if entry.get("kind") == KIND_EXCLUDED:
        return None, InstallRefusal("excluded", str(entry.get("reason") or ""))
    if decided == EXCLUDED and not held:
        return None, InstallRefusal("excluded", why)
    if entry.get("kind") == KIND_UPSTREAM_ONLY:
        return None, InstallRefusal(
            "upstream_only", "this Hermes skill carries code, so its files are not on this machine",
            tuple(f["path"] for f in entry.get("files") or [] if f.get("executable")))
    return entry, None


def catalog_record(target: Path, entry: dict) -> dict | None:
    """The provenance sidecar of ``target`` when a catalog install of ``entry`` wrote it
    (plain folder, plain ``manifest.json``, a ``source_catalog`` of ours, the entry's
    ``source_path`` and a ``source_files`` list); None for anything else: the owner's own
    skill, another source's import, the older network import of Hermes."""
    sidecar = target / "manifest.json"
    if target.is_symlink() or not target.is_dir() or sidecar.is_symlink() or not sidecar.is_file():
        return None
    try:
        data = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not (isinstance(data, dict) and data.get("imported") is True and data.get("source") == INSTALL_SOURCE
            and data.get("source_catalog") in CATALOG_INSTALLS
            and data.get("source_path") == f"{entry['path']}/SKILL.md"
            and isinstance(data.get("source_files"), list)):
        return None
    return data


def file_state(target: Path, record: dict) -> dict[str, list[str]]:
    """Each file the install recorded, against its recorded sha256: ``missing`` (deleted),
    ``edited`` (other bytes, or no longer a plain file) or ``intact``. Files the owner
    added beside them are not the catalog's: :func:`added_files` names those."""
    out: dict[str, list[str]] = {"missing": [], "edited": [], "intact": []}
    root = target.resolve()
    for item in record.get("source_files") or []:
        rel = item.get("path") if isinstance(item, dict) else None
        if not is_catalog_file(rel):
            continue
        parts = PurePosixPath(rel).parts
        if any(target.joinpath(*parts[:i + 1]).is_symlink() for i in range(len(parts))):
            out["edited"].append(rel)
            continue
        path = target / rel
        if not path.exists():
            out["missing"].append(rel)
            continue
        try:
            path.resolve().relative_to(root)
            data = path.read_bytes() if path.is_file() else None
        except (OSError, ValueError):
            data = None
        if data is None or not hmac.compare_digest(hashlib.sha256(data).hexdigest(), str(item.get("sha256"))):
            out["edited"].append(rel)
        else:
            out["intact"].append(rel)
    return out


def added_files(target: Path, record: dict) -> list[str]:
    """What is in the skill's folder and not in its install record: the owner's own files. A
    link is named and never followed; the hub's records and Python's caches are left out."""
    from .signing import _is_link_like

    def unreadable(exc: OSError) -> None:
        raise exc

    recorded = {item.get("path") for item in record.get("source_files") or [] if isinstance(item, dict)}
    out = []
    for current, folders, files in os.walk(target, onerror=unreadable, followlinks=False):
        here = Path(current)
        linked = [name for name in folders if _is_link_like(here / name)]
        folders[:] = [name for name in folders if name not in linked and name != "__pycache__"]
        for name in [*linked, *files]:
            rel = (here / name).relative_to(target).as_posix()
            if rel not in recorded and (rel == "SKILL.md" or rel not in RESERVED_TOP):
                out.append(rel)
    return sorted(out)


def _in_the_way(target: Path, record: dict, files: dict[str, bytes]) -> list[str]:
    """The files of the new version that would land on something the install did not write.
    Asked of the disk, so a name that differs only in case counts where the disk says it is
    the same file. The very bytes that would be written are not in the way."""
    recorded = {item.get("path") for item in record.get("source_files") or [] if isinstance(item, dict)}
    out = []
    for rel, data in files.items():
        path = target / rel
        if rel in recorded or not (path.is_symlink() or path.exists()):
            continue
        if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
            out.append(rel)
    return sorted(out)


def _not_plain(target: Path, rels: Iterable[str]) -> list[str]:
    """What stands where a file of ``rels`` goes and cannot be replaced by it: a link on the
    way to it, a folder or special file in its place, or a file where its folder goes. A write
    would fail there, or land somewhere else, and there is no file to keep a copy of."""
    from .signing import _is_link_like

    out = set()
    for rel in rels:
        parts = PurePosixPath(rel).parts
        for depth in range(1, len(parts) + 1):
            path = target.joinpath(*parts[:depth])
            if not os.path.lexists(path):
                break
            if _is_link_like(path) or not (path.is_file() if depth == len(parts) else path.is_dir()):
                out.add("/".join(parts[:depth]))
                break
    return sorted(out)


def _back_up(target: Path, rels: list[str], backup_dir: Path) -> list[str]:
    """Copy the owner's edited files of ``target`` under ``backup_dir`` (plain files only)."""
    import time

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    base = Path(backup_dir) / target.name / stamp
    counter = 1
    while base.exists():
        base = Path(backup_dir) / target.name / f"{stamp}-{counter}"
        counter += 1
    saved = []
    for rel in rels:
        src = target / rel
        if src.is_symlink() or not src.is_file():
            continue
        dest = base / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(src.read_bytes())
        saved.append(rel)
    return saved


async def repair(importer, ident: str, *, force: bool = False, backup_dir: Path | None = None,
                 root: Path | None = None, update: bool = False) -> tuple[dict | None, InstallRefusal | None]:
    """Restore an installed catalog skill from the vendored bytes (Hermes's
    ``repair-official --restore``). Only a folder a catalog install of that skill wrote is
    touched (``not_installed`` 404, ``not_from_catalog`` 409 otherwise). Deleted files are
    restored; a file whose bytes differ from what the install recorded is the owner's edit,
    so the repair is refused (``local_edits``, with the files) unless ``force``, which first
    keeps a copy of each edited file under ``backup_dir``. A file the owner added where the
    catalog's version has one is such an edit. A link or a folder where a file goes, or a file
    where a folder goes, is refused with ``force`` and without (``not_plain``): the owner moves
    it away. Nothing to do answers ``status: intact``.
    ``update`` (H147, the owner asked for the newer version, not for a repair) counts every
    deleted and every added file as an edit too, as ``nerva skills update`` does; with
    ``force`` an added file the new version has no file for stays where it is.
    ``(None, None)`` when the importer refused the write
    (``importer.outcome()`` says why)."""
    try:
        catalog = load(root)
    except CatalogError as exc:
        return None, InstallRefusal("catalog_unavailable", str(exc))
    entry, refused = _offered(resolve(catalog, ident), held=True)
    if refused is not None:
        return None, refused
    try:
        files = verified_files(catalog, entry)
    except CatalogError as exc:
        return None, InstallRefusal("catalog_unavailable", str(exc))
    target = Path(importer.skills_dir) / entry["slug"]
    if not target.exists() and not target.is_symlink():
        return None, InstallRefusal("not_installed", "this catalog skill is not installed")
    record = catalog_record(target, entry)
    if record is None:
        return None, InstallRefusal("not_from_catalog",
                                    "this folder was not written by a catalog install of this skill")
    refused = await asyncio.to_thread(_may_not_move, target, catalog, force=force)
    if refused is not None:
        return None, refused
    state = file_state(target, record)
    behind = str(record.get("source_commit") or "") != catalog.commit
    base = {"skill": entry["slug"], "path": entry["path"], "commit": catalog.commit,
            "missing": state["missing"], "edited": state["edited"]}
    if not state["missing"] and not state["edited"] and not behind:
        return {**base, "status": "intact", "changed": False, "restored": [], "replaced": [],
                "backed_up": [], "backup_dir": ""}, None
    odd = _not_plain(target, [*files, *state["edited"]])
    if odd:
        return None, InstallRefusal("not_plain", "what is there cannot be replaced by a file", tuple(odd))
    taken = _in_the_way(target, record, files)
    own = [rel for rel in added_files(target, record) if rel in taken or rel not in files] if update else []
    changed = sorted({*state["edited"], *taken, *own, *(state["missing"] if update else [])})
    if changed and not force:
        return None, InstallRefusal("local_edits", "the installed files were edited", tuple(changed))
    backed_up: list[str] = []
    replaced = sorted({*state["edited"], *taken})
    if replaced and backup_dir is not None:
        backed_up = _back_up(target, replaced, backup_dir)
    raw = files["SKILL.md"]
    ok = await importer._save_skill(
        entry["slug"], INSTALL_SOURCE, skill_md_text=raw.decode("utf-8"), skill_md_bytes=raw,
        provenance=provenance(catalog, entry, files),
        extra_files={rel: data for rel, data in files.items() if rel != "SKILL.md"},
        trust=package_scan.BUILTIN,
    )
    if not ok:
        return None, None
    repaired = bool(state["missing"] or replaced)
    return {**base, "status": "repaired" if repaired else "updated", "changed": True,
            "restored": state["missing"], "replaced": replaced, "backed_up": backed_up,
            "backup_dir": str(Path(backup_dir) / target.name) if backed_up and backup_dir is not None else ""}, None


async def owner_install(importer, ident: str, *, repair_it: bool = False, force: bool = False,
                        backup_dir: Path | None = None, root: Path | None = None, update: bool = False
                        ) -> tuple[dict | None, InstallRefusal | None]:
    """The owner's install (``POST /api/skills/catalog/install``). A skill not on disk yet is
    installed through :func:`install`; one a catalog install already wrote, or any call with
    ``repair_it``, goes through :func:`repair`, so an install never overwrites the owner's
    edits without ``force``. ``(None, None)`` when the importer refused the write."""
    try:
        catalog = load(root)
    except CatalogError as exc:
        return None, InstallRefusal("catalog_unavailable", str(exc))
    entry = resolve(catalog, ident)
    target = Path(importer.skills_dir) / str((entry or {}).get("slug") or "")
    held = entry is not None and catalog_record(target, entry) is not None
    entry, refused = _offered(entry, held=held)
    if refused is not None:
        return None, refused
    if repair_it or held:
        result, refused = await repair(importer, entry["slug"], force=force, backup_dir=backup_dir, root=root,
                                       update=update)
        if result is not None:
            result["action"] = "repair"
        return result, refused
    ok, refused = await install(importer, entry["slug"], root=root)
    if refused is not None or not ok:
        return None, refused
    return {"action": "install", "status": "installed", "changed": True, "skill": entry["slug"],
            "path": entry["path"], "commit": catalog.commit, "missing": [], "edited": [],
            "restored": [], "replaced": [], "backed_up": [], "backup_dir": ""}, None
