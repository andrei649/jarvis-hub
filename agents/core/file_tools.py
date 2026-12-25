"""file_tools.py — governed file tools reachable from the model loop (H20.R1).

Productivity work is mostly files, so the model-directed tool loop gets five
tools that are *governed by construction*:

  * ``file_read`` / ``file_list`` / ``file_search`` — ungated, but only inside
    the owner's :class:`FileScope` (resolved roots, no ``..`` traversal, no
    symlink escape, no secret-looking names) and bounded in bytes / entries /
    matches. ``file_search`` (Hermes absorption 3a) is a *literal* search by
    default, linear by construction. H303 added ``regex: true`` and a glob
    file-finding mode on the same containment: the file set always comes from
    :func:`_walk_files` (the read tools' rules), never from a tool walking the
    disk on its own. A regex is Python ``re`` syntax and semantics, run by ONE
    engine: a child Python process that is killed at the deadline
    (:func:`_py_regex_scan`) — ``re`` backtracks without bound on patterns no
    static check can list, so the only guarantee is a process the parent can kill.
    Ripgrep is deliberately not used for regex search: its Unicode classes
    (``\\w \\b \\s``) differ from Python's, so the rows would depend on whether it is
    installed, and its JSON output grows with the number of matches in a line
    (``\\w`` on a 2 MB line is gigabytes), which the parent cannot bound. Lines are
    matched whole, a file that is not UTF-8 is decoded with replacement
    characters, a nested unbounded repeat is refused (``regex_too_complex``,
    :func:`_regex_too_complex`) and so is a construct whose meaning depends on the
    regex flavour (``bad_regex``, :func:`_portability_error`). Dependency
    and build trees (:data:`NOISE_DIRS`, plain ``.gitignore`` directory names) are
    pruned unless ``include_ignored``; a glob may use ``{a,b}`` and a leading ``!``.
  * ``file_write`` / ``file_delete`` — gated ToolRPC tools (``gated=True``,
    ``trusted_execution=True``): a call from the sandbox never writes inline;
    it enqueues an ask-tier ``toolrpc.file_write`` task after ``tool.rpc`` kernel
    mediation, and the handler runs only from the approved task's execution.
    Every write/delete first snapshots the previous bytes so it is reversible
    by construction (``snapshot_ref`` → :func:`restore_snapshot`).

Governance (MOONSHOT §5):

* The privileged effect is the action kind :data:`KIND` (``file.write``, also
  used for deletes with ``op='delete'``). Its admissibility is
  :data:`FILE_WRITE_CONTRACT` (path inside roots, bytes ≤ cap, a snapshot
  reference). An *injected* kernel ``authorizer`` (``authorize(Action) ->
  Decision``) is consulted before the bytes move; a DENY refuses, a QUEUE
  refuses unless the call arrives through the approved-execution path
  (``approved=True`` is set only by :func:`register_file_tools`' closure, which
  the ToolRPC server reaches solely from :meth:`ToolRPCServer.execute`).
  Nothing here self-authorizes; the kernel registration itself is the
  integrator's edit (see the slice report).
* H506 (write half) — a file that *steers a future run* (``SOUL.md``,
  ``AGENTS.md``, ``CLAUDE.md``, ``GEMINI.md``, ``HEARTBEAT.md``, each with its
  gitignored ``.local`` overlay, plus ``.cursorrules`` and Cursor's ``*.mdc`` rules;
  see :data:`INSTRUCTION_FILE_NAMES`) is its own class on top of
  that contract, enforced in two places that are **not** the same strength:

  1. *On the production path*, :func:`register_file_tools` registers
     :meth:`FileTools.classify_mutation` as the ToolRPC ``classifier`` for both
     gated tools. The approval card the owner reads then names the class
     (``class='agent_instructions'``, title ``… — this file steers future runs``)
     instead of being byte-identical to a write to a scratch note, and
     :meth:`ToolRPCServer.execute` re-derives the class from the args about to run
     and refuses (``approval_class_mismatch``) unless the approved card carried it.
     So an instruction-file write executes only off an approval that told the
     owner what it was. This holds with the kernel off, which is the default, and
     no caller can pass it — the handler is never reached.
  2. *On this module's own API*, :meth:`FileTools._mutate` additionally refuses an
     instruction-file mutation without ``approved=True``, whatever the kernel says
     and whether or not it is on. This one is defense-in-depth for a future
     in-process caller of ``write_file`` / ``delete_file``; the shipped ToolRPC
     path passes it **by design**, because it only runs after the owner decided
     the card. It is therefore weaker than ``skill.install``'s permanent owner
     floor (:meth:`PromotionBroker.propose`), which has no caller-supplied flag at
     all — do not read the two as the same guarantee.

  The *read* half is not in this module: each loader of the class scans the body
  before a model is given it (``Agent._read_soul`` and ``read_identity`` through
  ``_scan_soul_body``, ``project_context`` through ``_detect``, ``heartbeat``
  through ``scan_heartbeat_config``; each asks ``security/instruction_scan.py`` for
  hidden orders and secrets being read or sent), and ``tests/test_h506_every_instruction_loader.py``
  drives one hostile corpus through all of them.
* Default-off: :func:`register_file_tools` is a no-op unless
  ``JARVIS_FILE_TOOLS`` is set. Roots come from ``JARVIS_FILE_ROOTS``
  (default ``data_path('workspace')``); the byte cap from
  ``JARVIS_FILE_MAX_BYTES`` (default 2 000 000).
* H505 — beside the secret-looking names, the scope refuses by location
  (:func:`_is_denied_system_or_hub_state`): the ``/etc/systemd`` tree, the credential
  folders even when a root names one (:data:`_DENIED_DIRS`), and everything in
  a data root of this installation — the running hub's, the unprofiled one, every other
  profile's — except its content folders (:data:`_HUB_CONTENT_DIRS`: ``workspace/``,
  ``outputs/``, …). The list names what is open, so a store nobody listed is refused.
  ``file_list`` and ``file_search`` meet entries without resolving each one, so they
  ask the same question (:func:`_state_denier`). ``JARVIS_FILE_WRITE_ROOTS`` confines
  ``file_write`` / ``file_patch`` / ``file_delete`` to narrower roots; a handler bound
  to a tree or a board card's workspace keeps it, and a setting that names only
  refused roots leaves nothing writable (:func:`_write_scope_from_env`). All of it is
  defence in depth for these six tools, not a sandbox: an approved terminal command is
  not bound by it, and a store its own setting (or a link) puts outside the data root is
  an ordinary file there.
* H661 — ``file_read`` pages (``offset`` / ``next_offset``), and the coordinator may
  hand it the tool-result spill directory as a read-only door (``spill_dirs``): an
  exact, absolute spill-file path is readable even when ``JARVIS_FILE_ROOTS`` points
  elsewhere, so the call a spilled result's notice names is one this tool accepts.
  Nothing is listed, searched or written through that door (:meth:`FileTools._spill_file`).
  A page of a spill, by either route, declares ``tainted``: the loop fences it and
  marks the turn as it did when the tool first answered (:meth:`FileTools._is_spill`).
* H444 — ``file_read`` also pages by whole lines (``line_offset`` / ``line_limit`` →
  ``next_line_offset``, bounded by ``max_bytes``; :func:`_line_page`). A .pdf / .docx
  is read once into memory within the 50 MB ceiling and parsed from those bytes, never
  the path (:func:`_admitted_bytes`); the parse is cached under their SHA-256
  (:class:`DocumentCache`), so later pages of an unchanged document are not parsed
  again (a stop on the load-dependent time budget is not cached). Extraction is
  budgeted (``extraction_incomplete``), and garbled pages and pages holding images
  are named beside the text (no OCR is performed). A .docx is walked in document
  order — tables, text boxes, headers/footers, notes — and its images, charts and
  equations are named (:func:`_docx_annotations`). Which files are documents, what is refused by name
  (``unsupported_document``) and the sentences for a person are :mod:`agents.core.document_reading`,
  which the chat page, ``@file:`` and Telegram share.
* H303 — a line window can be *numbered* (``line_numbers: true`` prefixes each line
  with its 1-based number, ``cat -n`` style) and *capped* per line (``max_line_chars``:
  a longer line is cut to that many characters plus :data:`LINE_CUT_MARKER`, still
  counted as one line, so one minified bundle line no longer fills a page by itself
  and ``next_line_offset`` stays exact). Numbered output caps at
  :data:`DEFAULT_LINE_CHARS` unless told otherwise; a plain window keeps H444's
  uncapped lines. ``file_search`` gained ``regex: true`` and a glob file-finding mode
  (``glob`` without ``pattern``) — see the first bullet.
* Local-first, no new dependencies, no shell; blocking file I/O runs in
  ``asyncio.to_thread`` so the event loop stays free.

Snapshots live under ``data_path('file_tools', 'snapshots')`` (never CWD):
``blobs/<sha256>`` holds the previous bytes (content-addressed) and
``<ref>.json`` the record (path, blob sha, whether the file existed, mode). A
``ref`` is the SHA-256 of the record's canonical JSON, so a tampered record no
longer matches its reference and restore refuses.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import fnmatch
import hashlib
import io
import json
import logging
import os
import re
import stat
import subprocess  # nosec B404 - fixed argv, no shell, explicit files only
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agents.core import document_reading, image_source, project_context, subagent_files
from agents.core.automation_contracts import ContractTemplate, predicate
from agents.core.env_config import env_flag, env_int, env_list
from agents.core.environments import SECRET_ENV_SUBSTRINGS
from agents.core.local_docs import (
    DOC_EXTS,
    DOCX_READ_KINDS,
    DOCX_VISUAL_KINDS,
    DocumentExtraction,
    extract_docx_document,
    extract_pdf_document,
    page_ranges,
    pdf_coverage_warning,
)
from agents.core.patch_match import (
    STRATEGIES,
    Applied,
    Edit,
    PatchRefused,
    apply_edits,
    depth_note,
    refuse_repeated,
    split_lines,
)
from agents.core.paths import (
    data_path,
    install_root,
    is_profile_name,
    profiles_root,
    user_skills_dir,
)
from agents.core.security.store_seal import open_file, seal_file, sealed_size
from agents.core.tool_result_store import SPILL_DIRNAME as _SPILL_DIRNAME
from agents.core.tool_result_store import is_reference as _is_spill_reference
from agents.core.tool_rpc import (
    MAX_IMAGE_BYTES,
    ToolContent,
    ToolRPCValidationError,
    checking_a_card,
    current_tool_actor,
    current_tool_turn,
)
from agents.core.wsl_paths import OtherDistribution, local_spelling

logger = logging.getLogger("jarvis.file_tools")

# ── vocabulary ───────────────────────────────────────────────────────────────

KIND = "file.write"
FLAG = "JARVIS_FILE_TOOLS"
ROOTS_ENV = "JARVIS_FILE_ROOTS"
WRITE_ROOTS_ENV = "JARVIS_FILE_WRITE_ROOTS"
MAX_BYTES_ENV = "JARVIS_FILE_MAX_BYTES"
DEFAULT_MAX_BYTES = 2_000_000
MAX_DOCUMENT_BYTES = 50_000_000
MAX_PATH_CHARS = 4096
#: H444 — ``file_read``'s line window: ``line_offset`` (1-based first line) and
#: ``line_limit`` (lines per page, default :data:`DEFAULT_LINE_LIMIT`). The window
#: is still bounded by ``max_bytes``.
DEFAULT_LINE_LIMIT = 500
MAX_LINE_LIMIT = 2000
#: H303 — the per-line cap of a line window (``max_line_chars``, in characters, the
#: newline aside). A longer line is cut to the cap and ends with :data:`LINE_CUT_MARKER`
#: naming how many characters were dropped; the paging does not change (a cut line is
#: still one line). Numbered output (``line_numbers``) caps at :data:`DEFAULT_LINE_CHARS`
#: unless ``max_line_chars`` says otherwise; a plain window has no cap unless asked.
DEFAULT_LINE_CHARS = 2000
MIN_LINE_CHARS = 8
MAX_LINE_CHARS = 100_000
LINE_CUT_MARKER = " …[+{more} chars]"
#: H444 — parsed documents a :class:`FileTools` keeps, keyed by the SHA-256 of the
#: admitted input bytes, so paging a document does not parse it again.
DOCUMENT_CACHE_ENTRIES = 8
DOCUMENT_CACHE_TEXT_BYTES = 64_000_000
#: The largest ``file_read`` offset (H661): the largest integer every JSON reader holds
#: exactly, and far past any file. Above it an offset is refused as ``bad_offset``
#: rather than reaching ``seek``, which raises ``ValueError`` past 2**63 and ``EINVAL``
#: past the filesystem's own size limit — neither of which is the reader's business.
MAX_OFFSET = 2**53 - 1
MAX_LIST_ENTRIES = 2000
# Hermes absorption 4h — a .pdf / .docx inside the roots is read as its text, through the
# same optional parsers the local-docs indexer uses (pypdf, python-docx); without them the
# refusal names the missing parser instead of handing the model a page of replacement
# characters. ``raw=true`` still returns the bytes.
DOCUMENT_SUFFIXES = frozenset(DOC_EXTS)
_DOCUMENT_PARSERS: dict[str, str | None] = {
    ".pdf": "pypdf",
    ".docx": "docx",
    ".xlsx": None,
    ".pptx": None,
    ".ods": None,
    ".odt": None,
    ".ipynb": None,
    ".epub": None,
    ".rtf": None,
}
# H297 — an image inside the roots is read as the image itself: a ToolContent result
# (a one-line summary plus the image part), which a model whose tool results carry
# images sees as a picture and any other model reads as its descriptor. The suffix only
# says "try": the type comes from the bytes (H520), bytes of no image page like any other
# file, and a type the providers do not take is handed on as PNG. ``raw=true`` (or an
# offset) always returns bytes.
IMAGE_SUFFIXES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    ".tif": "image/tiff", ".tiff": "image/tiff", ".avif": "image/avif",
}
DEFAULT_LIST_ENTRIES = 500
# file_search bounds. Each is a ceiling the result reports hitting (``truncated``
# plus ``stopped_by``) rather than a silent edge of the workspace.
MAX_PATTERN_CHARS = 512
MAX_GLOB_CHARS = 128
MAX_SEARCH_MATCHES = 500
DEFAULT_SEARCH_MATCHES = 50
MAX_MATCHES_PER_FILE = 20
MAX_SEARCH_FILES = 5000
MAX_SEARCH_SECONDS = 10.0
MATCH_LINE_CHARS = 8192
SNIPPET_CHARS = 200
_BINARY_PROBE_BYTES = 8192
#: H303 — one regex child process searches at most this many files / bytes of files. The
#: child writes at most ``MAX_MATCHES_PER_FILE`` snippets per file, so its output is
#: bounded by the batch (never by how many matches a line holds), and the files it is
#: given are explicit paths from :func:`_walk_files`.
REGEX_BATCH_FILES = 128
REGEX_BATCH_BYTES = 4_000_000
_UTF8_CONTINUATION = bytes(range(0x80, 0xC0))
#: H303 — regular files a search may *visit* (:data:`MAX_WALK_FILES`) and directory
#: entries it may *examine* (:data:`MAX_WALK_ENTRIES`: every file, directory, symlink and
#: secret-looking name the walk meets, matched or not). A glob search is not held to
#: :data:`MAX_SEARCH_FILES`, which counts files whose contents were searched, so files
#: that do not match never use up the budget that later directories need; and because
#: secret names and symlinks are examined but never yielded, only the entry cap and the
#: deadline (checked inside the walk) stop a tree made of them.
MAX_WALK_FILES = 100_000
MAX_WALK_ENTRIES = 200_000
#: H303 — directories a content or glob search does not descend into unless asked
#: (``include_ignored: true``): dependency, build and cache trees that hold thousands of
#: files nobody searches for, and that a code search tool skips by convention. The
#: count of pruned directories is reported as ``ignored``. ``.git`` is a secret path
#: (``hidden``). A ``path`` that is itself one of them is searched: only what lies
#: *below* the searched directory is pruned.
NOISE_DIRS = frozenset({
    "node_modules", "venv", ".venv", "__pycache__", "dist", "build", "target", ".tox",
    ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
})
MAX_GITIGNORE_BYTES = 65536
#: H303 — most alternatives a brace glob (``*.{py,md}``) may expand to.
MAX_GLOB_ALTERNATIVES = 32

# Names that are secrets by convention. A file whose *name* matches is refused
# for every operation, even inside the roots (the roots are a workspace, not a
# licence to read ``.env``). A name token (split on ``.``/``-``/``_``/space,
# upper-cased) equal to one of the SECRET_ENV_SUBSTRINGS (KEY, TOKEN, SECRET,
# PASSWORD, ...), its plural, or a well-known compound (APIKEY, ACCESSTOKEN,
# CLIENTSECRET, ...) refuses — whole tokens, so ``keyboard.md`` / ``authors.txt``
# stay readable while ``api_key.txt`` / ``secrets.json`` do not. So does an exact
# filename or extension from the lists below, and any secret directory
# component (``.ssh``, ``.aws``, ...). A doubtful case refuses — the safe side.
SECRET_FILE_NAMES = frozenset({
    ".env", ".envrc", ".netrc", "_netrc", ".npmrc", ".pypirc", ".htpasswd", ".pgpass",
    ".git-credentials", "credentials", "credentials.json", "secrets.yaml",
    "secrets.yml", "secrets.json", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
    "known_hosts", "authorized_keys", "shadow", "shadow-", "gshadow", "gshadow-",
    "passwd", "opasswd", "sudoers", "master.key",
})
SECRET_FILE_PREFIXES = (".env.", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")
SECRET_FILE_SUFFIXES = (
    ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".asc", ".gpg",
    ".ppk", ".ovpn",
)
SECRET_PATH_PARTS = frozenset({
    ".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker", ".password-store",
    "Keychains", ".config/gcloud", ".config/gh", "sudoers.d", ".git",
})
#: H505 — credential folders refused wherever they lie, a root the owner put on the folder
#: itself included (:data:`SECRET_PATH_PARTS` only sees names *below* a root).
_DENIED_DIRS = frozenset({
    ".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker", ".password-store", "sudoers.d",
    ".git",
})
#: The ones that take two names to recognise: the GitHub and Google Cloud sign-ins, the
#: macOS keychains, and the folder that holds the hub's own backup and signing keys unless
#: ``JARVIS_KEY_DIR`` moves it (``backup._key_dir``).
_DENIED_DIR_PAIRS = frozenset({
    (".config", "gh"), (".config", "gcloud"), (".config", "jarvis"), ("library", "keychains"),
})

#: H505 — the folders of a data root that hold content, not state. Everything else in a data
#: root is refused, so a store that is added later is refused without being listed: to open a
#: folder here, first check that no store, key or authority file lives in it
#: (``research_reports`` holds its cipher key, ``media`` its device list). ``*`` is one name
#: that starts with no dot (the board keeps ``.ownership`` beside the cards' folders).
_HUB_CONTENT_DIRS: tuple[tuple[str, ...], ...] = (
    ("workspace",),                                      # the tools' default root, and spills
    ("outputs",), ("reports",), ("media", "generated"),  # what the hub delivers files from
    ("plans",),                                          # the file /plan names to the model
    ("drive_ai",),                                       # the owner's synced Drive documents
    ("souls",),                                          # a profile's personas: a write names
                                                         # the class on its card (H506)
    # A board card's own folder and the files attached to it, on the default board and on
    # a named one (``kanban_db.workspaces_root`` / ``attachments_root``, home ``kanban``).
    ("kanban", "kanban", "workspaces", "*"), ("kanban", "kanban", "attachments", "*"),
    ("kanban", "kanban", "boards", "*", "workspaces", "*"),
    ("kanban", "kanban", "boards", "*", "attachments", "*"),
)

SECRET_NAME_TOKENS = frozenset(
    {word for base in SECRET_ENV_SUBSTRINGS for word in (base, f"{base}S")}
    | {
        "APIKEY", "APIKEYS", "ACCESSKEY", "SECRETKEY", "PRIVATEKEY", "PRIVKEY",
        "ACCESSTOKEN", "AUTHTOKEN", "REFRESHTOKEN", "IDTOKEN", "CLIENTSECRET",
        "PASSWD", "CREDS", "KEYRING", "KEYCHAIN", "WALLET", "SEEDPHRASE", "MNEMONIC",
    }
)

_SCOPE_REASONS = frozenset({
    "bad_path", "outside_scope", "symlink_escape", "secret_path", "other_wsl_distro",
})


class FileScopeError(ValueError):
    """A path was refused by the scope; ``reason`` is a bounded public code."""

    def __init__(self, reason: str) -> None:
        self.reason = reason if reason in _SCOPE_REASONS else "bad_path"
        super().__init__(self.reason)


# ── secret-name policy ───────────────────────────────────────────────────────

def _name_tokens(name: str) -> list[str]:
    out: list[str] = []
    current: list[str] = []
    for ch in name.upper():
        if ch.isalnum():
            current.append(ch)
        elif current:
            out.append("".join(current))
            current = []
    if current:
        out.append("".join(current))
    return out


def looks_secret_name(name: str) -> bool:
    """True when a file/dir *name* is a secret by convention (see module doc)."""
    lowered = str(name or "").lower()
    if not lowered:
        return False
    if lowered in SECRET_FILE_NAMES or lowered in {p.lower() for p in SECRET_PATH_PARTS}:
        return True
    if lowered.startswith(SECRET_FILE_PREFIXES) or lowered.endswith(SECRET_FILE_SUFFIXES):
        return True
    return any(token in SECRET_NAME_TOKENS for token in _name_tokens(lowered))


def _fold(text: str) -> str:
    """*text* as a case-insensitive file system compares names (macOS, Windows)."""
    return (text if text.isascii() else unicodedata.normalize("NFC", text)).casefold()


def _parts_below(path: Path, base: Path) -> tuple[str, ...] | None:
    """*path*'s components below *base* (``()`` for *base* itself), or ``None`` outside it.

    On a case-insensitive file system ``~/NERVA`` opens ``~/nerva`` and resolving keeps the
    caller's spelling, so a prefix that differs only in case is asked of the file system.
    """
    depth = len(base.parts)
    if path == base or base in path.parents:
        return path.parts[depth:]
    if len(path.parts) < depth:
        return None
    head = Path(*path.parts[:depth])
    if _fold(str(head)) != _fold(str(base)):
        return None
    try:
        same = os.path.samefile(head, base)
    except FileNotFoundError:
        same = False
    except OSError:
        same = True                 # it cannot be told apart from the data root
    return path.parts[depth:] if same else None


@dataclass(frozen=True)
class _HubPlaces:
    """Where this installation keeps its state (real paths)."""

    data_roots: tuple[Path, ...]    # the running hub's, then the unprofiled one
    profiles: tuple[Path, ...]      # hold every named profile's data root
    beside: tuple[Path, ...]        # what the hub keeps next to a data root, all refused


def _hub_places() -> _HubPlaces | None:
    """The places, resolved now — ``None`` when the data root cannot be determined."""
    try:
        data, install = data_path(), install_root()
        real = data.resolve()
        roots = (real,) if install == data else tuple(dict.fromkeys((real, install.resolve())))
        named = list(roots)
        # A data root reached through a link has its neighbours beside the link.
        named += [base.parent.resolve() / base.name
                  for base in dict.fromkeys((data, install))
                  if base.is_symlink() or (hasattr(base, "is_junction") and base.is_junction())]
        beside = [base.parent / name for base in named
                  for name in (f"{base.name}-forget-archives", f".{base.name}-channel-claims",
                               f".{base.name}-artifacts.lock")]
        skills = user_skills_dir()  # a packaged install's: a skill is changed by its own tools
        if skills is not None:
            beside.append(skills.resolve())
    except (OSError, RuntimeError):
        return None
    return _HubPlaces(roots, tuple(profiles_root(base) for base in named), tuple(beside))


def _is_hub_content(path: Path, parts: Sequence[str]) -> bool:
    """True when *parts*, below a data root, are in a content folder (:data:`_HUB_CONTENT_DIRS`)
    or name an existing folder on the way to one, which a listing shows and a walk enters."""
    names = tuple(_fold(part) for part in parts)
    for shape in _HUB_CONTENT_DIRS:
        if all(want == name or (want == "*" and not name.startswith("."))
               for want, name in zip(shape, names, strict=False)) and (
                len(names) >= len(shape) or path.is_dir()):
            return True
    return False


def _is_denied_system_or_hub_state(resolved: Path, places: _HubPlaces | None = None) -> bool:
    """H505: deny system service and credential trees, and Nerva's own runtime state.

    In a data root only :data:`_HUB_CONTENT_DIRS` is open. *places* is :func:`_hub_places`
    when the caller already holds it (a listing or a walk asks about many paths); without
    it they are located here. When they cannot be located, nothing can be told apart from
    the hub's state and everything is refused.
    """
    posix = resolved.as_posix()
    if posix == "/etc/systemd" or posix.startswith("/etc/systemd/"):
        return True
    names = tuple(_fold(part) for part in resolved.parts)
    if not _DENIED_DIRS.isdisjoint(names) or any(
            pair in _DENIED_DIR_PAIRS for pair in zip(names, names[1:], strict=False)):
        return True
    places = places or _hub_places()
    if places is None:
        return True
    for root in places.data_roots:
        parts = _parts_below(resolved, root)
        if parts and not _is_hub_content(resolved, parts):
            return True
    for folder in places.profiles:
        parts = _parts_below(resolved, folder)
        if not parts:
            continue
        if not is_profile_name(_fold(parts[0])):
            return True             # what a removal or an import keeps between profiles
        if len(parts) == 1:
            return not resolved.is_dir()
        if not _is_hub_content(resolved, parts[1:]):
            return True
    return any(_parts_below(resolved, folder) is not None for folder in places.beside)


def _state_denier() -> Callable[[Path], bool]:
    """:func:`_is_denied_system_or_hub_state` for the many entries of one listing or walk.

    ``file_list`` and ``file_search`` meet entries without resolving each through
    :meth:`FileScope.resolve`, so under a broad root (a home folder that also holds the
    data root) they would show, and search inside, what ``file_read`` refuses. They ask
    here instead. The places are located once, and an entry that cannot be refused —
    outside all of them, or inside the default workspace — is answered from its spelling,
    so a large tree pays no path arithmetic per entry. Every other entry gets the scope's
    own answer. Entries must be real paths (no symlink in them), as a walk that follows no
    link produces below a directory the scope resolved (so none lies in a folder of
    :data:`_DENIED_DIRS`), and the caller hides those folders by name (:func:`_has_secret_part`).
    """
    places = _hub_places()
    if places is None:
        return lambda entry: True
    guarded = tuple(_fold(str(base)) for base in
                    (*places.data_roots, *places.profiles, *places.beside))
    work = _fold(str(places.data_roots[0] / "workspace")) + os.sep

    def denied(entry: Path) -> bool:
        spelled = _fold(str(entry))
        if ".config" not in spelled and not entry.as_posix().startswith("/etc/systemd") and (
                spelled.startswith(work) or not spelled.startswith(guarded)):
            return False
        return _is_denied_system_or_hub_state(entry, places)

    return denied


#: ``(setting, root)`` pairs already warned about: one warning each per process.
_warned_state_roots: set[tuple[str, str]] = set()


def _warn_refused_roots(setting: str, scope: FileScope) -> FileScope:
    """Say once that a root *setting* names is itself refused by location (H505).

    The root is kept: every path in it answers ``secret_path``, and a setting whose roots
    are all refused must not fall back to one the owner did not name.
    """
    for root in scope.roots:
        key = (setting, str(root))
        if key not in _warned_state_roots and _is_denied_system_or_hub_state(root):
            _warned_state_roots.add(key)
            # FP: logs the setting name and folder path only, no credential material.
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            logger.warning(
                "%s lists %s, which is a system or credential folder or part of Nerva's own "
                "state, so the file tools refuse everything in it. In the data root they open "
                "only %s; for other files name a folder outside the data root", setting, root,
                ", ".join("/".join(shape) for shape in _HUB_CONTENT_DIRS))
    return scope


def _has_secret_part(relative_parts: Sequence[str]) -> bool:
    joined = "/".join(relative_parts)
    for part in SECRET_PATH_PARTS:
        if "/" in part:
            if f"/{joined}/".find(f"/{part}/") >= 0:
                return True
        elif part in relative_parts:
            return True
    return any(looks_secret_name(part) for part in relative_parts)


# ── instruction-file policy (H506) ───────────────────────────────────────────

# Files whose *contents* steer a future run. ``Agent._load_soul``
# (agents/core/agent.py) reads ``SOUL.local.md`` → ``SOUL.md`` straight into the
# system prompt, and the assistant harnesses around this repo load ``AGENTS.md``
# / ``CLAUDE.md`` / ``GEMINI.md`` / ``.cursorrules`` / ``.cursor/rules/*.mdc`` as
# standing instructions.
# Writing one of these is not an ordinary edit — it is an edit to what Nerva will
# be *told to do* next time — so it is its own class layered on top of
# ``file.write``: the owner's approval card names it, and the approved execution
# is refused unless the card did (see the module docstring for which half of this
# is on the production path and which is defense-in-depth on this API).
#
# Matched on the *basename*, in any directory inside the roots: an instruction
# file is wherever the harness that reads it looks, and ``_load_soul`` alone
# searches three roots. The trade is deliberate and known — an owner-legitimate
# note called ``claude.md`` anywhere in the workspace now always asks — and
# asking is the side of that trade to be wrong on.
#
# The gitignored ``.local`` overlay is part of the *rule*, not an extra name: every
# loader here prefers ``<name>.local.md`` over ``<name>.md`` when it exists —
# ``Agent._load_soul`` for ``SOUL.local.md``, ``core/heartbeat.py`` for
# ``HEARTBEAT.local.md`` (whose contents become CRON-SCHEDULED agent runs), the
# assistant harnesses for ``CLAUDE.local.md`` / ``AGENTS.local.md``. So the overlays are
# *derived* from the roster below instead of being listed one by one: a name added here
# brings its overlay with it, and none can be forgotten. The first cut spelled two of
# them out by hand, which left ``CLAUDE.local.md`` — same authority, same loader — asking
# with the title of a scratch note.
INSTRUCTION_BASE_NAMES = frozenset({
    "soul.md", "agents.md", "claude.md", "gemini.md", ".cursorrules", "heartbeat.md",
    # H670: the shared behaviour contract every agent's system prompt starts with
    # (``Agent.identity_path``), and with it ``identity.local.md``, the per-install override.
    "identity.md",
})


def _local_overlay(name: str) -> str | None:
    """``claude.md`` → ``claude.local.md``; ``None`` for a name with no stem to overlay."""
    stem, dot, ext = name.rpartition(".")
    return f"{stem}.local.{ext}" if stem and dot else None


#: The roster plus the ``.local`` overlay of every name that has one.
INSTRUCTION_FILE_NAMES = frozenset(INSTRUCTION_BASE_NAMES).union(
    overlay for overlay in map(_local_overlay, INSTRUCTION_BASE_NAMES) if overlay
)
#: Cursor's *current* rules format — ``.cursor/rules/<anything>.mdc`` — which superseded
#: the single ``.cursorrules`` file the roster already covers. Those rule files are named
#: freely, so this half of the class is matched by extension: an ``.mdc`` file is a rules
#: file by convention, and it is read as standing instructions like the rest.
INSTRUCTION_FILE_SUFFIXES = (".mdc",)
INSTRUCTION_CLASS = "agent_instructions"
#: The one line the owner reads on the approval card. It is the whole point of the
#: class: the ask for SOUL.md must not look like the ask for a scratch note.
INSTRUCTION_NOTICE = "this file steers future runs"


def looks_instruction_name(name: object) -> bool:
    """True when a file *name* is one a future run is steered by (case-insensitive)."""
    lowered = str(name or "").strip().lower()
    if not lowered:
        return False
    return lowered in INSTRUCTION_FILE_NAMES or lowered.endswith(INSTRUCTION_FILE_SUFFIXES)


def instruction_labels(*names: object) -> dict[str, Any] | None:
    """The H506 class labels when any of *names* steers a future run, else ``None``.

    One builder for both sides of the approval — the card :meth:`ToolRPCServer.handle`
    enqueues and the floor inside :meth:`FileTools._mutate` — so the two can never
    disagree about what is in the class.
    """
    if not any(looks_instruction_name(name) for name in names):
        return None
    return {
        "class": INSTRUCTION_CLASS,
        "steers_future_runs": True,
        "notice": INSTRUCTION_NOTICE,
    }


def _here(path: str) -> str:
    """*path* as this system writes it: a person under WSL pastes ``C:\\x``, and one on Windows ``/mnt/c/x`` (H217)."""
    try:
        return local_spelling(path)
    except OtherDistribution:
        raise FileScopeError("other_wsl_distro") from None


def _requested_name(raw_path: object) -> str:
    """The basename as the caller spelled it, *before* symlink resolution.

    :meth:`FileScope.resolve` already returns a fully realpath-ed target, so a
    write aimed at ``notes.md`` that is a symlink to ``SOUL.md`` arrives here
    already named ``SOUL.md`` — the resolved name covers that direction. The
    reverse it does not cover: ``SOUL.md`` symlinked onto ``real.md`` resolves to
    ``real.md``, while every harness still *reads* it through the ``SOUL.md``
    name. So the spelling the caller used is checked as well.
    """
    if not isinstance(raw_path, str) or not raw_path:
        return ""
    try:
        return Path(_here(raw_path)).name
    except (OSError, ValueError):  # pragma: no cover - defensive
        return ""


# ── scope ────────────────────────────────────────────────────────────────────

def _without_workspace_data(setting: str, roots: list[str]) -> list[str]:
    """*roots* minus any that reaches the Nerva Workspace's company data (NWS-17).

    The workspace module is imported only when roots are configured, so the default path
    never loads it; its guard keeps every other root unchanged and in order.
    """
    if not roots:
        return roots
    from agents.core.workspace import config as workspace_config

    return workspace_config.hub_roots_without_workspace(setting, roots)


class FileScope:
    """The owner-configured roots every file tool must stay inside."""

    def __init__(self, roots: Sequence[str | Path]) -> None:
        resolved: list[Path] = []
        for raw in roots or ():
            text = str(raw or "").strip()
            if not text:
                continue
            root = Path(local_spelling(text)).expanduser()
            if not root.is_absolute():
                raise ValueError("file roots must be absolute paths")
            resolved.append(root.resolve())
        if not resolved:
            raise ValueError("file scope needs at least one root")
        self._roots: tuple[Path, ...] = tuple(dict.fromkeys(resolved))

    @classmethod
    def from_env(cls) -> FileScope:
        """``JARVIS_FILE_ROOTS``, else ``data_path('workspace')``.

        A configured root that is, contains or lies inside the Nerva Workspace data
        directory (company data) is dropped with one warning, and when none is left the
        default applies (:func:`_without_workspace_data`, BACKLOG NWS-17).
        """
        roots = _without_workspace_data(ROOTS_ENV, env_list(ROOTS_ENV))
        if not roots:
            return cls([str(data_path("workspace"))])
        return _warn_refused_roots(ROOTS_ENV, cls(roots))

    @property
    def roots(self) -> tuple[Path, ...]:
        return self._roots

    def root_for(self, path: Path) -> Path | None:
        for root in self._roots:
            if path == root or root in path.parents:
                return root
        return None

    def resolve(self, path: object) -> Path:
        """Resolve *path* (absolute, or relative to the first root) inside the scope.

        Refuses with :class:`FileScopeError`: ``bad_path`` (not a bounded string),
        ``outside_scope`` (lexically outside every root — ``..`` traversal
        included), ``symlink_escape`` (lexically inside, but a symlink points out)
        and ``secret_path`` (a secret-looking name or directory component, or a place
        refused by location: :func:`_is_denied_system_or_hub_state`).
        """
        if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS:
            raise FileScopeError("bad_path")
        if "\x00" in path or path != path.strip():
            raise FileScopeError("bad_path")
        if os.name == "nt" and path.startswith("~") and path != "~" and not path.startswith(("~/", "~\\")):
            home_prefix = path.split("/", 1)[0].split("\\", 1)[0]
            if not Path(home_prefix).expanduser().is_dir():
                raise FileScopeError("bad_path")
        candidate = Path(_here(path)).expanduser()
        if not candidate.is_absolute():
            candidate = self._roots[0] / candidate
        lexical = Path(os.path.normpath(str(candidate)))
        if self.root_for(lexical) is None:
            raise FileScopeError("outside_scope")
        try:
            resolved = lexical.resolve()
        except (OSError, RuntimeError):
            raise FileScopeError("bad_path") from None
        root = self.root_for(resolved)
        if root is None:
            raise FileScopeError("symlink_escape")
        relative = resolved.relative_to(root).parts
        if _has_secret_part(relative) or _is_denied_system_or_hub_state(resolved):
            raise FileScopeError("secret_path")
        return resolved


class _NoWriteScope(FileScope):
    """The write scope when ``JARVIS_FILE_WRITE_ROOTS`` names roots and none may be used.

    It holds no root, so every target is outside it: the confinement the owner asked for
    fails closed instead of disappearing (H505).
    """

    def __init__(self) -> None:
        self._roots = ()

    def resolve(self, path: object) -> Path:
        raise FileScopeError("outside_scope")


#: The "nothing is writable" warning is logged once per process, not once per turn.
_warned_no_write_root = False


def _write_scope_from_env() -> FileScope | None:
    """The owner's write roots (``JARVIS_FILE_WRITE_ROOTS``), or ``None`` when unset.

    Unset or blank confines nothing: a write may land wherever a read may. Once the
    setting names a root it can only narrow. A root the hub refuses (one that reaches
    Nerva Workspace company data, :func:`_without_workspace_data`) is dropped, and when
    that leaves none the result is a scope with no root — ``file_write``, ``file_patch``
    and ``file_delete`` are refused everywhere — never "no confinement".
    """
    global _warned_no_write_root
    named = env_list(WRITE_ROOTS_ENV)
    if not named:
        return None
    kept = _without_workspace_data(WRITE_ROOTS_ENV, named)
    if kept:
        return _warn_refused_roots(WRITE_ROOTS_ENV, FileScope(kept))
    if not _warned_no_write_root:
        _warned_no_write_root = True
        logger.warning(
            "%s names no root the file tools may use, so file_write, file_patch and "
            "file_delete are refused everywhere until it names one (reads are unchanged); "
            "unset it to let writes follow %s again", WRITE_ROOTS_ENV, ROOTS_ENV)
    return _NoWriteScope()


# ── the write contract (the kernel kind's admissibility) ─────────────────────

def _file_write_contract_template() -> ContractTemplate:
    def right_kind(view, now):
        return view.get("kind") == KIND

    def known_op(view, now):
        return view.get("op") in ("write", "delete")

    def path_is_absolute(view, now):
        path = view.get("path")
        return isinstance(path, str) and bool(path) and Path(path).is_absolute()

    def path_inside_roots(view, now):
        path = view.get("path")
        root = view.get("root")
        if not isinstance(path, str) or not isinstance(root, str) or not root:
            return False
        resolved = Path(path)
        root_path = Path(root)
        return resolved == root_path or root_path in resolved.parents

    def bytes_within_cap(view, now):
        size = view.get("bytes")
        cap = view.get("max_bytes")
        if isinstance(size, bool) or isinstance(cap, bool):
            return False
        return isinstance(size, int) and isinstance(cap, int) and 0 <= size <= cap

    def has_snapshot_ref(view, now):
        ref = view.get("snapshot_ref")
        return isinstance(ref, str) and len(ref) == 64 and all(
            ch in "0123456789abcdef" for ch in ref
        )

    return ContractTemplate(kind="file_write", constraints=(
        predicate("right_kind", right_kind, reason="invalid_kind"),
        predicate("known_op", known_op, reason="invalid_op"),
        predicate("path_is_absolute", path_is_absolute, reason="bad_path"),
        predicate("path_inside_roots", path_inside_roots, reason="outside_scope"),
        predicate("bytes_within_cap", bytes_within_cap, reason="too_large"),
        predicate("has_snapshot_ref", has_snapshot_ref, reason="missing_snapshot"),
    ), description=(
        "Admissibility for a governed file write/delete: inside the owner's roots, "
        "under the byte cap, and reversible through a recorded snapshot."
    ))


FILE_WRITE_CONTRACT = _file_write_contract_template()


# ── snapshots ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Snapshot:
    """What a write/delete replaced; enough to put the file back exactly."""

    path: str
    existed: bool
    blob_sha: str
    size: int
    mode: int
    created_at: float

    def __post_init__(self) -> None:
        if not self.path or not Path(self.path).is_absolute():
            raise ValueError("snapshot path must be absolute")
        if len(self.blob_sha) != 64 or any(c not in "0123456789abcdef" for c in self.blob_sha):
            raise ValueError("snapshot blob sha must be hex sha256")
        if isinstance(self.size, bool) or not isinstance(self.size, int) or self.size < 0:
            raise ValueError("snapshot size must be a non-negative int")
        if isinstance(self.mode, bool) or not isinstance(self.mode, int) or self.mode < 0:
            raise ValueError("snapshot mode must be a non-negative int")

    def canonical(self) -> str:
        return json.dumps({
            "path": self.path,
            "existed": self.existed,
            "blob_sha": self.blob_sha,
            "size": self.size,
            "mode": self.mode,
            "created_at": self.created_at,
        }, sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    @property
    def ref(self) -> str:
        return hashlib.sha256(self.canonical().encode("utf-8")).hexdigest()


def _is_ref(ref: object) -> bool:
    return isinstance(ref, str) and len(ref) == 64 and all(
        c in "0123456789abcdef" for c in ref
    )


class SnapshotStore:
    """Content-addressed blobs + fingerprinted records on the local disk."""

    def __init__(self, directory: Path | None = None) -> None:
        self._dir = Path(directory) if directory is not None else data_path(
            "file_tools", "snapshots"
        )

    @property
    def directory(self) -> Path:
        return self._dir

    def _blob_path(self, sha: str) -> Path:
        return self._dir / "blobs" / sha

    def _record_path(self, ref: str) -> Path:
        return self._dir / f"{ref}.json"

    def take(self, target: Path, *, now: float | None = None) -> Snapshot:
        """Record what is at *target* right now (or that nothing is)."""
        existed = target.exists()
        data = b""
        mode = 0
        if existed:
            info = target.stat()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("not_a_file")
            data = target.read_bytes()
            mode = stat.S_IMODE(info.st_mode)
        return self.take_captured(target, existed=existed, data=data, mode=mode, now=now)

    def take_captured(self, target: Path, *, existed: bool, data: bytes,
                      mode: int, now: float | None = None) -> Snapshot:
        """Persist bytes already read through a scoped file descriptor.

        The pre-undo path uses this rather than opening the name a second time.
        Its record/blob format is exactly the existing SnapshotStore format.
        """
        if not isinstance(data, bytes) or not isinstance(existed, bool):
            raise ValueError("invalid captured snapshot")
        if not existed and (data or mode):
            raise ValueError("invalid absent snapshot")
        from .file_checkpoint_history import HISTORY_SUPPORTED, _locked

        if HISTORY_SUPPORTED:
            with _locked(self._dir):
                return self._persist_captured(target, existed=existed, data=data,
                                              mode=mode, now=now)
        return self._persist_captured(target, existed=existed, data=data,
                                      mode=mode, now=now)

    def _persist_captured(self, target: Path, *, existed: bool, data: bytes,
                          mode: int, now: float | None) -> Snapshot:
        from .file_checkpoint_history import MAX_CAPTURE_BYTES

        sha = hashlib.sha256(data).hexdigest()
        snap = Snapshot(
            path=str(target), existed=existed, blob_sha=sha, size=len(data),
            mode=mode, created_at=float(time.time() if now is None else now),
        )
        self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        blobs = self._dir / "blobs"
        blobs.mkdir(parents=True, exist_ok=True, mode=0o700)
        blob = self._blob_path(sha)
        if not blob.exists():
            # H495: the copy of a file that holds a credential is encrypted.
            _atomic_write(blob, seal_file(data, cap=MAX_CAPTURE_BYTES), mode=0o600)
        # Capture already knows the exact size. A corrupt existing blob must
        # not expand a bounded preimage into an unbounded verification read.
        from .checkpoint_windows_write import is_reparse_or_link

        if is_reparse_or_link(blob):
            raise OSError("snapshot verification failed")
        fd = os.open(blob, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
        try:
            info = os.fstat(fd)
            longest = max(len(data), min(sealed_size(len(data)), MAX_CAPTURE_BYTES))
            if not stat.S_ISREG(info.st_mode) or info.st_size > longest:
                raise OSError("snapshot verification failed")
            with os.fdopen(os.dup(fd), "rb") as handle:
                if open_file(handle.read(longest + 1)) != data:
                    raise OSError("snapshot verification failed")
        finally:
            os.close(fd)
        _atomic_write(self._record_path(snap.ref), snap.canonical().encode("utf-8"), mode=0o600)
        if self.load(snap.ref) is None:
            raise OSError("snapshot verification failed")
        return snap

    def load(self, ref: str) -> Snapshot | None:
        if not _is_ref(ref):
            return None
        record = self._record_path(ref)
        try:
            raw = json.loads(record.read_text(encoding="utf-8"))
            snap = Snapshot(
                path=str(raw["path"]), existed=bool(raw["existed"]),
                blob_sha=str(raw["blob_sha"]), size=int(raw["size"]),
                mode=int(raw["mode"]), created_at=float(raw["created_at"]),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if snap.ref != ref:
            logger.warning("file snapshot record fingerprint mismatch: %s", ref)
            return None
        return snap

    def blob(self, snap: Snapshot) -> bytes | None:
        try:
            data = open_file(self._blob_path(snap.blob_sha).read_bytes())
        except OSError:
            return None
        if hashlib.sha256(data).hexdigest() != snap.blob_sha:
            logger.warning("file snapshot blob digest mismatch: %s", snap.blob_sha)
            return None
        return data

    def prune(
        self,
        *,
        max_count: int = 500,
        max_age_seconds: float | None = None,
        protected_refs: Sequence[str] = (),
        now: float | None = None,
    ) -> dict[str, int]:
        """H304 — prune old/excess snapshot records and unreferenced blobs."""
        if not self._dir.is_dir():
            return {"removed_records": 0, "removed_blobs": 0, "kept_records": 0}
        ts_now = float(time.time() if now is None else now)
        protected = {str(r) for r in protected_refs if _is_ref(r)}
        records: list[tuple[float, str, Path, str]] = []
        for entry in sorted(self._dir.glob("*.json")):
            ref = entry.stem
            snap = self.load(ref)
            if snap is None:
                continue
            records.append((snap.created_at, ref, entry, snap.blob_sha))
        records.sort(key=lambda item: (item[0], item[1]), reverse=True)
        keep_cap = max(0, int(max_count))
        kept_shas: set[str] = set()
        removed_records = 0
        kept_records = 0
        for idx, (created_at, ref, record_path, blob_sha) in enumerate(records):
            expired = max_age_seconds is not None and (ts_now - created_at) > float(max_age_seconds)
            over_cap = idx >= keep_cap
            if ref not in protected and (expired or over_cap):
                with contextlib.suppress(OSError):
                    record_path.unlink()
                    removed_records += 1
                continue
            kept_records += 1
            kept_shas.add(blob_sha)
        removed_blobs = 0
        blobs_dir = self._dir / "blobs"
        if blobs_dir.is_dir():
            for blob_file in sorted(blobs_dir.iterdir()):
                if blob_file.is_file() and blob_file.name not in kept_shas:
                    with contextlib.suppress(OSError):
                        blob_file.unlink()
                        removed_blobs += 1
        return {
            "removed_records": removed_records,
            "removed_blobs": removed_blobs,
            "kept_records": kept_records,
        }


def _atomic_write(target: Path, data: bytes, *, mode: int | None = None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".nerva-", dir=str(target.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
        if hasattr(os, "O_DIRECTORY"):
            # The file is in place by now; a drive that cannot sync a folder (a Windows one seen
            # from WSL) must not turn that into a failed write.
            with contextlib.suppress(OSError):
                directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# ── the tools ────────────────────────────────────────────────────────────────

def patch_new_text(args: Mapping[str, Any]) -> str:
    """Every line a ``file_patch`` call would put into the file, for a look before it runs."""
    if isinstance(args.get("patch"), str) and args["patch"].strip():
        hunks: list[Any] = _parse_v4a_hunks(args["patch"])
    elif isinstance(args.get("patches"), list) and args["patches"]:
        hunks = args["patches"]
    else:
        hunks = [args]
    return "\n".join(str(hunk["new_text"]) for hunk in hunks)


#: Parts of the V4A form that change more than the one file of the call. They were dropped in
#: silence once, so the rest of such a patch ran and looked complete.
_V4A_REFUSED = {
    "*** Add File:": ("patch_adds_file", "file_patch changes a file that exists. Write a new file with file_write."),
    "*** Delete File:": ("patch_deletes_file", "file_patch does not delete. Send the edits alone, and file_delete for that file."),
    "*** Move to:": ("patch_moves_file", "file_patch does not rename. Send the edits alone; write the new file with file_write "
                                         "and delete the old one with file_delete."),
}


def _patch_files(patch_text: str) -> list[str]:
    """The files a patch text names: V4A ``*** Update File:`` lines, or the ``+++`` lines above
    the hunks of each file of a unified diff."""
    named: list[str] = []
    in_hunk = False
    lines = patch_text.splitlines()
    for i, raw in enumerate(lines):
        raw = raw if in_hunk else raw.lstrip()      # an indented header is one; in a hunk it is a line of the file
        in_hunk = in_hunk or raw.startswith(("@@", "*** Begin Patch"))
        if raw.startswith("*** Update File:"):
            named.append(raw.removeprefix("*** Update File:").strip())
        elif raw.startswith("+++ ") and (not in_hunk or lines[i - 1].startswith("--- ") and "".join(lines[i + 1:i + 2]).startswith("@@")):
            named.append(re.sub(r"^b/", "", raw[4:].split("\t", 1)[0].strip()))
    return named


def _check_patch_files(patch_text: str, path: str, *, resolved: bool) -> None:
    """Refuse a patch that names another file than *path*. A name may be shorter than the path
    (it is written from the project's folder). *path* may be the shorter one only before it is
    *resolved*: which file it is, is known when the patch runs."""
    def parts(name: str) -> list[str]:
        return [p for p in os.path.normcase(os.path.normpath(name)).replace("\\", "/").split("/") if p not in ("", ".")]

    mine = parts(path)
    for name in _patch_files(patch_text):
        its = parts(name)
        short = its if resolved else min(its, mine, key=len)
        if not its or mine[-len(short):] != short or its[-len(short):] != short:
            shown = "".join(c for c in name if c.isprintable())[:120]
            raise PatchRefused("patch_names_other_file", f"The patch names {shown!r}, which is not the file in path. "
                                                         "file_patch changes one file: send one call for each file.")


#: Bytes that the look before a card may read: it runs on the event loop.
_MAX_INTAKE_LOOK = 2_000_000
_V4A_LINE = "Each line of a hunk must begin with a space (unchanged), '-' (removed) or '+' (new)."
#: ``@@ -12,7 +12,8 @@ name`` of a unified diff. A model's line numbers are often wrong and a file
#: moves on, so they never choose a place.
_UNIFIED_AT = re.compile(r"-\d+(?:,\d+)?\s+\+\d+(?:,\d+)?(?:\s|@|$)")


def _v4a_anchor(header: str) -> str:
    """The line that an ``@@ text`` header names, or ``""``."""
    said = header[2:].strip()
    if _UNIFIED_AT.match(said):
        return ""
    said = said.removesuffix("@@").strip()
    return said if any(c.isalnum() for c in said) else ""


def _parse_v4a_hunks(patch_text: str) -> list[dict[str, Any]]:
    """H304: a V4A text, or the hunks of a unified diff, as :class:`Edit` fields. Nothing in it is
    passed over: a line that is not understood refuses the patch, so no part of it runs alone."""
    hunks: list[dict[str, Any]] = []
    cur: list[tuple[str, str]] = []             # ("-", "+" or " ", the line)
    anchors: list[str] = []
    in_hunk = begun = ended = at_end = False

    def _refuse(detail: str) -> None:
        raise PatchRefused("invalid_v4a_patch", detail)

    def _flush() -> None:
        nonlocal at_end
        while cur and cur[-1] == ("", ""):      # empty lines between two places or after the end
            cur.pop()
        if any(mark in ("-", "+") or line for mark, line in cur):
            old = [line for mark, line in cur if mark != "+"]
            if not any(line.strip() for line in old):
                _refuse("A place has no text of the file in it, so nothing says where it is. Add an unchanged line "
                        "beside the change.")
            hunks.append({"old_text": "".join(line + "\n" for line in old),
                          "new_text": "".join(line + "\n" for mark, line in cur if mark != "-"),
                          "whole_lines": True, "anchors": tuple(anchors), "at_end": at_end})
            anchors.clear()
        cur.clear()
        at_end = False

    for number, raw in enumerate(split_lines(patch_text), 1):
        raw = raw if in_hunk else raw.lstrip()
        refused = next((said for mark, said in _V4A_REFUSED.items() if raw.startswith(mark)), None)
        if refused is not None:
            raise PatchRefused(*refused)
        if raw.startswith("*** Begin Patch"):
            if begun and not ended:
                _refuse(f"Line {number} begins a second patch before the first one ends.")
            _flush()
            in_hunk = begun = True
            ended = False
        elif raw.startswith("*** End Patch"):
            _flush()
            ended = True
        elif ended:
            if raw.strip() and not raw.startswith("```"):
                _refuse(f"Line {number} comes after *** End Patch.")
        elif raw.startswith("*** Update File:"):
            _flush()
            anchors.clear()
            in_hunk = True
        elif raw.startswith("@@"):
            _flush()
            in_hunk = True
            if anchor := _v4a_anchor(raw):
                anchors.append(anchor)
        elif not in_hunk:
            if raw.startswith(("+", "-")) and not raw.startswith(("+++ ", "--- ")):
                _refuse(f"Line {number} is a change above the first @@ line. Begin every place with @@.")
        elif raw[:1] in ("-", "+", " "):
            if at_end:
                _refuse(f"Line {number} comes after *** End of File. Begin the next place with @@.")
            cur.append((raw[0], raw[1:]))
        elif raw == "":
            cur.append(("", ""))
        elif raw.startswith("*** End of File"):
            at_end = True
        elif not raw.startswith("\\ No newline"):
            _refuse(f"{_V4A_LINE} Line {number} does not.")
    if begun and not ended:
        _refuse("The patch has no *** End Patch line, so its end may be missing. Send all of it again.")
    _flush()
    if anchors:
        _refuse("The last @@ line has no change below it.")
    if not hunks:
        _refuse("The patch has no change in it: begin each place with an @@ line.")
    if all(hunk["old_text"] == hunk["new_text"] for hunk in hunks):
        _refuse("The patch removes nothing and adds nothing: mark the changed lines with '-' and '+'.")
    # A place that is shown and left alone changes nothing.
    return [hunk for hunk in hunks if hunk["old_text"] != hunk["new_text"]]


def _patch_edits(args: Mapping[str, Any]) -> list[Edit]:
    """What ``old_text``/``new_text``, a ``patches`` list or a V4A ``patch`` asks for."""
    v4a, patches = args.get("patch"), args.get("patches")
    if isinstance(v4a, str) and v4a.strip():
        return [Edit.from_mapping(hunk) for hunk in _parse_v4a_hunks(v4a)]
    if isinstance(patches, list) and patches:
        if not all(isinstance(hunk, Mapping) for hunk in patches):
            raise ValueError("bad_patch")
        return [Edit(e.old, e.new, e.replace_all) for e in map(Edit.from_mapping, patches)]
    plain = Edit.from_mapping(args)
    return [Edit(plain.old, plain.new, plain.replace_all)]


def _applied_note(applied: Applied) -> str | None:
    """What an edit's own text does not show about where and how it went in, or None."""
    loose = [STRATEGIES[name] for name in dict.fromkeys(applied.strategies) if name != "exact"]
    if not loose:
        return depth_note(applied) or None
    spans = ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in applied.lines[:8]) + (" and more" if len(applied.lines) > 8 else "")
    return (f"Not an exact match: the text was found {'; '.join(loose)} (lines {spans}). "
            "New lines take the indentation of the file, and what the edit leaves alone stays as the file has it.")


def edited_text(before: str, args: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """H543 — ``(after, note)`` of a waiting ``file_patch`` request on *before*, as the edit itself
    makes it, for a surface that draws the difference; ``(None, why)`` when it would be refused."""
    try:
        applied = apply_edits(before, _patch_edits(args))
    except ValueError as exc:
        return None, (f"As the file is now, this edit would be refused ({str(exc) or 'bad_patch'}). "
                      f"{getattr(exc, 'detail', '')}").strip()
    return applied.text, _applied_note(applied)


def _unified_diff_preview(label: str, before: str, after: str, *, max_chars: int = 4000) -> str:
    import difflib

    diff_lines = list(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{label}",
            tofile=f"b/{label}",
            n=3,
        )
    )
    rendered = "".join(diff_lines)
    if len(rendered) > max_chars:
        return rendered[:max_chars] + "\n... [diff truncated]"
    return rendered


def _post_edit_syntax_check(target: Path, content: str) -> dict[str, Any]:
    """H304: lightweight deterministic syntax check on Python and JSON edits. The file is written
    by now, so whatever the parser says is an answer, never an error."""
    suffix = target.suffix.lower()
    content = content.removeprefix("\ufeff")
    if suffix == ".py":
        import ast

        try:
            ast.parse(content, filename=target.name)
            return {"syntax_checked": True, "syntax_ok": True}
        except SyntaxError as exc:
            return {
                "syntax_checked": True,
                "syntax_ok": False,
                "syntax_error": f"line {exc.lineno}: {exc.msg}",
            }
        except (ValueError, RecursionError, MemoryError) as exc:
            return {"syntax_checked": False, "syntax_ok": True, "syntax_error": f"not checked: {type(exc).__name__}"}
    if suffix == ".json":
        try:
            json.loads(content)
            return {"syntax_checked": True, "syntax_ok": True}
        except ValueError as exc:
            return {
                "syntax_checked": True,
                "syntax_ok": False,
                "syntax_error": str(exc)[:200],
            }
        except (RecursionError, MemoryError) as exc:
            return {"syntax_checked": False, "syntax_ok": True, "syntax_error": f"not checked: {type(exc).__name__}"}
    return {"syntax_checked": False, "syntax_ok": True}


def _bounded_int(value: object, default: int, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(minimum, min(maximum, value))


def _lsp_old_text(target: Path) -> str | None | bool:
    """The text a language server's baseline sees: the file's, None for a new file, or
    False (no baseline) when it is too large, not UTF-8 or not a regular file."""
    from .codeintel.lsp.manager import MAX_EDIT_BYTES

    try:
        if target.is_file():
            if target.stat().st_size > MAX_EDIT_BYTES:
                return False
            return target.read_bytes().decode("utf-8")
        return False if target.exists() else None
    except (OSError, UnicodeDecodeError):
        return False


def _valid_offset(value: object) -> bool:
    """An int in ``0..MAX_OFFSET`` — not a bool, not a float, not a string of digits."""
    return (not isinstance(value, bool) and isinstance(value, int)
            and 0 <= value <= MAX_OFFSET)


def _mutation_result(result: dict, target: Path, op: str, outcome: str, *,
                     attempt_id: str | None = None, verified: bool = False,
                     record: bool = True) -> dict:
    """Preserve legacy fields and add this resolved attempt's limited observation.

    Refused means the byte effect was never entered; applied means it returned,
    without read-back; unknown covers an effect whose outcome is uncertain.
    Cancellation and escaping errors return no receipt. A ToolRPC-scrubbed path
    is not a stable identity.
    """
    if attempt_id is not None and record:
        from .turn_outcome import record_file_mutation_result
        record_file_mutation_result(
            hashlib.sha256(str(target).encode('utf-8')).hexdigest(), op,
            'verified' if verified else ('applied_unverified' if outcome == 'applied' else outcome),
            attempt_id)
    return {
        **result,
        "mutation_receipt": {"path": str(target), "op": op, "outcome": outcome},
    }


async def _with_project_context(result: dict, target: Path) -> dict:
    """H594 — a read tool's result carries the convention files of *target*'s directory
    chain the turn has not been given (tainted, so the loop fences it); off the loop. A
    script's call (no tool turn) gets none: the model sees only what the script prints, so
    the files stay due for the model's own reads."""
    if project_context.current() is None or current_tool_turn() is None:
        return result
    return await asyncio.to_thread(project_context.attach, result, target)


class FileTools:
    """Scope-bound file handlers. ``authorizer`` is the injected kernel hook."""

    def __init__(
        self,
        scope: FileScope | None = None,
        *,
        write_scope: FileScope | None = None,
        snapshots: SnapshotStore | None = None,
        max_bytes: int | None = None,
        authorizer: Callable[..., Any] | None = None,
        audit: Any = None,
        agent: str = "jarvis",
        spill_dirs: Sequence[str | Path] = (),
    ) -> None:
        self.scope = scope if scope is not None else FileScope.from_env()
        if write_scope is not None:
            self.write_scope: FileScope | None = write_scope
        elif scope is None:
            self.write_scope = _write_scope_from_env()
        else:
            self.write_scope = None
        self.snapshots = snapshots if snapshots is not None else SnapshotStore()
        # Private storage/effect primitive. Owner-facing rollback still requires a
        # separately mediated command; this is not registered as a ToolRPC tool.
        from .file_checkpoint_history import FileCheckpointHistory

        self.history = FileCheckpointHistory(self.snapshots, self.scope)
        cap = max_bytes if max_bytes is not None else env_int(
            MAX_BYTES_ENV, DEFAULT_MAX_BYTES, minimum=1
        )
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            raise ValueError("max_bytes must be a positive int")
        self.max_bytes = cap
        self._authorizer = authorizer
        self._audit = audit
        self.agent = agent
        # H661 — directories of Nerva's own spilled tool results that `file_read` (and
        # nothing else) may open *by exact spill name* even when the owner's roots do
        # not contain them. Empty by default: only the coordinator, which writes the
        # spills and hands their paths to the model, opens this door.
        dirs: list[Path] = []
        for raw in spill_dirs or ():
            text = str(raw or "").strip()
            if not text:
                continue
            directory = Path(text).expanduser()
            if not directory.is_absolute():
                raise ValueError("spill directories must be absolute paths")
            dirs.append(directory.resolve())
        self._spill_dirs: tuple[Path, ...] = tuple(dict.fromkeys(dirs))
        self._documents = DocumentCache()

    @classmethod
    def from_env(cls, *, authorizer: Callable[..., Any] | None = None, audit: Any = None,
                 spill_dirs: Sequence[str | Path] = ()) -> FileTools:
        return cls(FileScope.from_env(), write_scope=_write_scope_from_env(),
                   authorizer=authorizer, audit=audit, spill_dirs=spill_dirs)

    # ── what file_read may open ──────────────────────────────────────────────

    def _spill_file(self, raw_path: object) -> Path | None:
        """The spill file *raw_path* names, or ``None`` — the read-only door (H661).

        A spilled result's notice names its file by absolute path; an owner who set
        ``JARVIS_FILE_ROOTS`` has, without meaning to, moved that path outside the
        scope, and the model is back to re-running the tool. So a path is admitted
        here — for ``file_read`` only — when all of these hold, and refused otherwise:

        * it is absolute and already normal (no ``..``, no symlinked spelling: the
          path must equal its own resolution, which is what the store emits);
        * its parent *is* one of the configured spill directories — never a child of
          one, so nothing nested is reachable;
        * its name has the store's reference shape (``<tool>-<hash>.json|txt``) and
          does not look like a secret by the scope's own rule.

        Nothing is listed or searched through this door and nothing is written: the
        name is only known to a turn that was told it.
        """
        if not self._spill_dirs or not isinstance(raw_path, str) or not raw_path:
            return None
        if len(raw_path) > MAX_PATH_CHARS or "\x00" in raw_path or raw_path != raw_path.strip():
            return None
        candidate = Path(raw_path)
        if not candidate.is_absolute() or str(candidate) != os.path.normpath(raw_path):
            return None
        name = candidate.name
        if not _is_spill_reference(name) or looks_secret_name(name):
            return None
        if candidate.parent not in self._spill_dirs:
            return None
        try:
            if candidate.resolve() != candidate:
                return None
        except (OSError, RuntimeError):
            return None
        return candidate

    def _resolve_read(self, raw_path: object) -> Path:
        """What ``file_read`` opens: the scope's answer, or a spill through the door.

        The scope's refusal stands unless the door admits the path, so a secret name,
        a symlink out of the roots or a traversal is refused exactly as before.
        """
        try:
            return self.scope.resolve(raw_path)
        except FileScopeError:
            spill = self._spill_file(raw_path)
            if spill is None:
                raise
            return spill

    def _is_spill(self, target: Path) -> bool:
        """True when *target* holds (part of) one of Nerva's spilled tool results (H661).

        A spill is a tool's output parked on disk: reading or searching it must not
        launder it into trusted file text. Its file name cannot say reliably which tool
        wrote it (names are sanitised, a secret-looking one is replaced), so every file
        directly in a spill directory counts as third-party — a finished spill, or a
        stream's temp file a crash left behind — in a configured spill directory or in
        any directory with the store's name, reached by the owner's roots or the door.
        The store writes nothing nested and no document types there, so a subfolder or
        a document read through the extractor is not covered (and not reachable today).
        """
        # H552: a binary block an MCP server sent is cached under <data>/mcp_cache/<server>/
        # and is third-party content in exactly the same sense.
        return (target.parent in self._spill_dirs or target.parent.name == _SPILL_DIRNAME
                or target.parent.parent.name == "mcp_cache")

    def reaches(self, raw_path: object) -> bool:
        """True when ``file_read`` would open *raw_path* now — the probe a notice asks
        before it names a call (H661). A refusal of any kind, or no file there, is no."""
        try:
            target = self._resolve_read(raw_path)
            return target.is_file()
        except (FileScopeError, OSError, ValueError):
            return False

    def place(self, name: str, args: Mapping[str, Any], answer: Any = None) -> dict[str, Any] | None:
        """H544 — ``{path, line, end_line}`` of what a call of these tools is about, for the owner's own
        client to show beside the running call; None when that is not to be shown. *answer* is what
        the call answered: a read then names the lines it got, not those it asked for.

        Nothing else of the arguments leaves here: no text, no pattern. A path the scope refuses is
        not named, and neither is one whose own words hold a credential or a character that a
        screen does not show."""
        raw = args.get("path")
        try:
            target = self.scope.roots[0] if raw is None and name in ("file_list", "file_search") else self.scope.resolve(raw)
        except (FileScopeError, IndexError):
            return None
        from .security.store_scrub import scrub_stored_text

        shown = str(target)
        if any(unicodedata.category(char)[0] == "C" or char in "\u2028\u2029" for char in shown) \
                or scrub_stored_text(shown) != shown:
            return None
        span = None
        if name == "file_read":
            span = _lines_read(target, args, answer)
        elif name == "file_patch" and answer is None:
            planned = self._plan_patch(target, args)
            if isinstance(planned, tuple):
                span = _changed_lines(planned[1], planned[2].text)
        return {"path": shown, **({"line": span[0], "end_line": span[1]} if span else {})}

    # ── ungated ──────────────────────────────────────────────────────────────

    async def read_file(self, args: Mapping[str, Any]) -> dict:
        """One bounded page of a file, starting at ``offset`` (H661).

        A read that stops before the end says where the next page starts
        (``next_offset``), so a file bigger than one page — a spilled tool result is
        the case this exists for — is reachable to its last byte without re-running
        whatever produced it. A bad ``offset`` — not an int, negative, or past
        :data:`MAX_OFFSET` — is refused by name: reading from 0 instead would return
        the first page labelled as the one that was asked for. An offset at or past
        the end is an empty final page, answered without seeking there. A page of a
        spilled tool result says ``tainted``, so the loop fences it and marks the turn
        exactly as it did when the tool first answered (:meth:`_is_spill`).
        """
        offset = args.get("offset")
        if offset is None:
            offset = 0
        elif not _valid_offset(offset):
            return {"ok": False, "reason": "bad_offset"}
        line_format = _line_format_args(args)
        if isinstance(line_format, str):
            return {"ok": False, "reason": line_format}
        window = _line_window_args(args)
        if isinstance(window, str):
            return {"ok": False, "reason": window}
        try:
            target = self._resolve_read(args.get("path"))
        except FileScopeError as exc:
            return {"ok": False, "reason": exc.reason}
        limit = _bounded_int(args.get("max_bytes"), self.max_bytes, minimum=1, maximum=self.max_bytes)
        raw = args.get("raw") is True
        pages = None
        if args.get("pages") is not None:
            pages = document_reading.page_range(args["pages"])
            if pages is None or raw:
                return {"ok": False, "reason": "bad_pages", "detail": _BAD_PAGES}

        def _read() -> dict:
            if not target.exists():
                return {"ok": False, "reason": "not_found"}
            if not target.is_file():
                return {"ok": False, "reason": "not_a_file"}
            size = target.stat().st_size
            suffix = target.suffix.lower()
            if not raw:
                kind, head = suffix, b"\x00"
                if suffix not in DOCUMENT_SUFFIXES and size and not self._is_spill(target):
                    with target.open("rb") as handle:
                        head = handle.read(document_reading.HEAD_BYTES)
                    try:
                        kind = document_reading.detect(target.name, head)
                    except document_reading.Unsupported as why:
                        return _unsupported(why)
                if kind in DOCUMENT_SUFFIXES:
                    page = _read_document(target, size, limit, offset, cache=self._documents,
                                          window=window, line_format=line_format, kind=kind, pages=pages)
                    if b"\x00" in head or page.get("reason") != "extraction_failed":
                        return page         # else a text that only begins like a document
            if pages is not None:
                return _no_pages("this file")
            if window is not None:
                with target.open("rb") as handle:
                    page = {"ok": True, "path": str(target),
                            **_line_page(handle, *window, budget=limit, **line_format),
                            "size": size}
                if not raw and _no_text(target, page["content"]):
                    page["not_text"] = _NOT_TEXT
                if self._is_spill(target):
                    page["tainted"] = True
                return page
            if not raw and offset == 0 and suffix in IMAGE_SUFFIXES:
                image = _read_image(target, size)
                if image is not None:
                    return image
            data = b""
            if offset < size:
                with target.open("rb") as handle:
                    handle.seek(offset)
                    data = handle.read(limit)
            page = {"ok": True, "path": str(target), **_page(data, offset=offset, total=size),
                    "size": size}
            if not raw and _no_text(target, page["content"]):
                page["not_text"] = _NOT_TEXT
            if self._is_spill(target):
                page["tainted"] = True
            return page

        try:
            result = await asyncio.to_thread(_read)
        except (OSError, ValueError, OverflowError) as exc:
            return {"ok": False, "reason": "io_error", "detail": exc.__class__.__name__}
        if isinstance(result, ToolContent) or result.get("ok") is True:
            subagent_files.note(target, "read")             # H197
        if isinstance(result, ToolContent):
            self._record("file.read", str(target), ok=True)
            result.structured = await _with_project_context(result.structured, target)
            return result
        self._record("file.read", str(target), ok=result.get("ok") is True)
        return await _with_project_context(result, target)   # H594

    async def list_dir(self, args: Mapping[str, Any]) -> dict:
        raw_path = args.get("path")
        if raw_path is None:
            raw_path = str(self.scope.roots[0])
        try:
            target = self.scope.resolve(raw_path)
        except FileScopeError as exc:
            return {"ok": False, "reason": exc.reason}
        limit = _bounded_int(
            args.get("max_entries"), DEFAULT_LIST_ENTRIES, minimum=1, maximum=MAX_LIST_ENTRIES
        )

        def _list() -> dict:
            if not target.exists():
                return {"ok": False, "reason": "not_found"}
            if not target.is_dir():
                return {"ok": False, "reason": "not_a_dir"}
            entries: list[dict] = []
            hidden = 0
            denied = _state_denier()    # H505: Nerva's own state is not listed either
            names = sorted(os.listdir(target))
            for name in names:
                if looks_secret_name(name) or denied(target / name):
                    hidden += 1
                    continue
                if len(entries) >= limit:
                    break
                child = target / name
                try:
                    info = child.lstat()
                except OSError:
                    continue
                if stat.S_ISLNK(info.st_mode):
                    kind = "symlink"
                elif stat.S_ISDIR(info.st_mode):
                    kind = "dir"
                elif stat.S_ISREG(info.st_mode):
                    kind = "file"
                else:
                    kind = "other"
                entries.append({"name": name, "type": kind, "size": int(info.st_size)})
            visible = len(names) - hidden
            return {
                "ok": True,
                "path": str(target),
                "entries": entries,
                "hidden": hidden,
                "truncated": visible > len(entries),
            }

        try:
            result = await asyncio.to_thread(_list)
        except OSError as exc:
            return {"ok": False, "reason": "io_error", "detail": exc.__class__.__name__}
        self._record("file.list", str(target), ok=result.get("ok") is True)
        return await _with_project_context(result, target)   # H594

    async def search_files(self, args: Mapping[str, Any]) -> dict:
        """Find lines containing *pattern* under *path* (a directory, or one file) —
        or, with ``glob`` and no ``pattern``, find files by name (H303).

        A scan with the read tools' containment and nothing more: it never follows a
        symlink, skips every secret-looking name (counted as ``hidden``), reads only
        regular files under the byte cap, skips binaries (a NUL in the first 8 KiB)
        and returns a bounded snippet rather than the line. Matches, matches per file,
        files searched, files visited and wall-clock seconds are all capped; a search
        that hit a cap says ``truncated`` and names the cap in ``stopped_by`` instead
        of pretending the workspace ended there. Dependency and build trees
        (:data:`NOISE_DIRS`, plain directory names in the root's ``.gitignore``) are
        not entered unless ``include_ignored`` is true; ``ignored`` counts them.

        ``mode`` names what ran: ``literal`` (the default, linear by construction,
        each line matched on its first 8 KiB), ``regex`` (``regex: true``, each line
        matched whole) or ``glob`` (files matching ``glob`` under ``path``, listed with
        their size and not read, so the byte cap does not apply, and bounded by
        :data:`MAX_WALK_FILES` visited files rather than by files searched).

        A regex is Python ``re`` syntax and semantics and runs in a killable Python
        child process (:func:`_py_regex_scan`) over batches of the walk's own files —
        the only engine, so what a pattern matches never depends on what is installed.
        An invalid or flavour-dependent pattern is ``bad_regex``, a nested unbounded
        repeat ``regex_too_complex``; lines are matched whole and split on ``\\n``
        only, and a file that is not valid UTF-8 is decoded with replacement
        characters. A pattern Python's ``re`` cannot finish before the deadline stops
        the search with ``stopped_by: "deadline"`` and the rows found so far.
        ``files_scanned`` counts files consumed up to the one that reached a cap; on a
        deadline stop it counts only files whose search finished.

        A glob (``*``, ``?``, ``[seq]``, ``{a,b}`` alternation, a leading ``!`` to
        negate) without a ``/`` is matched against the file name, one with a ``/``
        against the path relative to ``path``; ``*`` crosses directories.
        """
        try:
            clean = _preflight_search(dict(args))
        except ToolRPCValidationError as exc:
            refusal: dict[str, Any] = {"ok": False, "reason": exc.reason}
            if exc.reason == "bad_regex":
                refusal["detail"] = _regex_error(args.get("pattern"))
            return refusal
        raw_path = clean.get("path")
        if raw_path is None:
            raw_path = str(self.scope.roots[0])
        try:
            target = self.scope.resolve(raw_path)
        except FileScopeError as exc:
            return {"ok": False, "reason": exc.reason}
        pattern = clean.get("pattern")
        case_sensitive = bool(clean.get("case_sensitive", False))
        whole_word = bool(clean.get("whole_word", False))
        glob = clean.get("glob")
        regex = bool(clean.get("regex", False))
        mode = "glob" if pattern is None else "regex" if regex else "literal"
        limit = _bounded_int(
            clean.get("max_matches"), DEFAULT_SEARCH_MATCHES,
            minimum=1, maximum=MAX_SEARCH_MATCHES,
        )
        regex_source = ""
        if mode == "regex":
            try:
                _compile_regex(pattern, case_sensitive=case_sensitive, whole_word=whole_word)
            except re.error as exc:
                return {"ok": False, "reason": "bad_regex", "detail": str(exc)[:200]}
            regex_source = _regex_source(pattern, whole_word)
        compiled_glob = _compile_glob(glob) if glob is not None else None
        include_ignored = bool(clean.get("include_ignored", False))
        needle = pattern if case_sensitive or pattern is None else pattern.lower()
        root = self.scope.root_for(target) or target
        deadline = time.monotonic() + MAX_SEARCH_SECONDS
        max_bytes = self.max_bytes
        skip_dirs: frozenset[str] = frozenset()
        skip_rooted: frozenset[str] = frozenset()
        if not include_ignored:
            ignored_any, skip_rooted = _gitignore_dirs(root)
            skip_dirs = NOISE_DIRS | ignored_any

        def _scan_literal(file: Path, data: bytes) -> tuple[list[dict], bool]:
            """Literal matches in one file's bytes, and whether its per-file cap was hit.
            Each line is matched on its first :data:`MATCH_LINE_CHARS` characters."""
            rows: list[dict] = []
            for lineno, line in enumerate(_text_lines(data.decode("utf-8", errors="replace")), 1):
                hay = line[:MATCH_LINE_CHARS]
                index = _find_literal(hay if case_sensitive else hay.lower(), needle, whole_word)
                if index < 0:
                    continue
                if len(rows) >= MAX_MATCHES_PER_FILE:
                    return rows, True
                rows.append({"path": str(file), "line": lineno, "text": _snippet(hay, index, len(needle))})
            return rows, False

        def _search() -> dict:
            if not target.exists():
                return {"ok": False, "reason": "not_found"}
            if not (target.is_file() or target.is_dir()):
                return {"ok": False, "reason": "not_a_file"}
            matches: list[dict] = []
            files: list[dict] = []
            tainted = False
            counts = {
                "files_scanned": 0, "files_matched": 0, "files_capped": 0, "hidden": 0,
                "binary": 0, "large": 0, "symlink": 0, "ignored": 0, "visited": 0,
                "entries": 0,
            }
            stopped_by: str | None = None
            unavailable = False
            #: Regex files waiting for the child process: ``(file, size)``.
            batch: list[tuple[Path, int]] = []
            batch_bytes = 0

            def _take(rows: list[dict], capped: bool, file: Path) -> bool:
                """Fold one file's rows into the result; True once the global limit is
                reached (``stopped_by`` then names it)."""
                nonlocal stopped_by, tainted
                if capped:
                    counts["files_capped"] += 1
                if rows:
                    counts["files_matched"] += 1
                    tainted = tainted or self._is_spill(file)
                for row in rows:
                    matches.append(row)
                    if len(matches) >= limit:
                        stopped_by = "max_matches"
                        return True
                return False

            def _flush() -> None:
                """Search the pending regex batch in the killable child and fold its files,
                in walk order, into the result. A batch cut by the deadline keeps the rows
                of the files finished before the kill and counts only those."""
                nonlocal stopped_by, batch, batch_bytes, unavailable
                pending, batch, batch_bytes = batch, [], 0
                if not pending or stopped_by == "max_matches":
                    return
                answer = _py_regex_scan([file for file, _ in pending], regex_source,
                                        ignore_case=not case_sensitive, deadline=deadline,
                                        max_bytes=max_bytes, ceiling=MAX_SEARCH_SECONDS)
                if answer is None:
                    unavailable = True
                    return
                found, timed_out = answer
                for file, _ in pending:
                    if timed_out and file not in found:
                        continue    # cut by the deadline before it was searched: not counted
                    counts["files_scanned"] += 1
                    rows, capped = found.get(file, ([], False))
                    if _take(rows, capped, file):
                        return
                if timed_out:
                    stopped_by = "deadline"

            for file, size in _walk_files(target, root, counts, skip_dirs=skip_dirs,
                                          skip_rooted=skip_rooted, deadline=deadline,
                                          max_entries=MAX_WALK_ENTRIES):
                if time.monotonic() > deadline:
                    stopped_by = "deadline"
                    break
                counts["visited"] += 1
                if counts["visited"] > MAX_WALK_FILES or (
                        mode != "glob"
                        and counts["files_scanned"] + len(batch) >= MAX_SEARCH_FILES):
                    stopped_by = "max_files"
                    break
                if mode == "glob":
                    counts["files_scanned"] += 1      # a glob search "scans" what it visits
                    if not _glob_matches(file, target, compiled_glob):
                        continue
                    counts["files_matched"] += 1
                    files.append({"path": str(file), "size": size})
                    if len(files) >= limit:
                        stopped_by = "max_matches"
                        break
                    continue
                if compiled_glob is not None and not _glob_matches(file, target, compiled_glob):
                    continue
                if size > max_bytes:
                    counts["large"] += 1
                    continue
                with file.open("rb") as handle:
                    probe = handle.read(_BINARY_PROBE_BYTES)
                    if b"\x00" in probe:
                        counts["binary"] += 1
                        continue
                    # A regex search leaves the file to the child; a literal one reads it here.
                    data = b"" if mode == "regex" else probe + handle.read(
                        max(0, max_bytes - len(probe)))
                if mode == "regex":
                    batch.append((file, size))
                    batch_bytes += min(size, max_bytes)
                    if len(batch) >= REGEX_BATCH_FILES or batch_bytes >= REGEX_BATCH_BYTES:
                        _flush()
                else:
                    counts["files_scanned"] += 1
                    _take(*_scan_literal(file, data), file)
                if stopped_by is not None or unavailable:
                    break
            walk_stop = counts.get("walk_stopped")
            if walk_stop is not None and stopped_by is None:
                stopped_by = walk_stop        # the walk itself ran out of entries or time
            if mode == "regex" and not unavailable and stopped_by in (None, "max_files"):
                # A walk that ended (or hit the file cap) still owes the pending batch.
                _flush()
            if unavailable:
                return {
                    "ok": False, "reason": "regex_unavailable",
                    "detail": "regex search runs in a Python child process and none can be "
                              "started in this build; search a literal phrase instead",
                }
            result: dict[str, Any] = {
                "ok": True,
                "path": str(target),
                "mode": mode,
                "pattern": pattern,
                "regex": mode == "regex",
                "case_sensitive": case_sensitive,
                "whole_word": whole_word,
                "glob": glob,
            }
            if mode == "glob":
                result["files"] = files
            else:
                result["matches"] = matches
            if mode == "regex":
                result["engine"] = "python"
            result.update({
                "files_scanned": counts["files_scanned"],
                "files_matched": counts["files_matched"],
                "files_capped": counts["files_capped"],
                "hidden": counts["hidden"],
                "ignored": counts["ignored"],
                "include_ignored": include_ignored,
                "skipped": {
                    "binary": counts["binary"], "large": counts["large"],
                    "symlink": counts["symlink"],
                },
                "truncated": stopped_by is not None,
                "stopped_by": stopped_by,
            })
            if tainted:
                # A snippet of a spilled tool result is that tool's output (H661).
                result["tainted"] = True
            return result

        try:
            result = await asyncio.to_thread(_search)
        except OSError as exc:
            return {"ok": False, "reason": "io_error", "detail": exc.__class__.__name__}
        what = (f"glob {glob}" if mode == "glob" else f"regex {pattern[:120]}" if mode == "regex"
                else pattern[:120])
        self._record(
            "file.search", f"{target}: {what}", ok=result.get("ok") is True,
            matches=len(result.get("matches") or result.get("files") or ()),
        )
        for path in dict.fromkeys(row.get("path") for row in result.get("matches") or ()):
            subagent_files.note(path, "search")             # H197: lines of it were given out
        return await _with_project_context(result, target)   # H594

    # ── gated (reversible by construction) ───────────────────────────────────

    async def write_file(self, args: Mapping[str, Any], *, approved: bool = False,
                         replaces: bytes | None = None) -> dict:
        """Snapshot the previous bytes, then replace the file atomically.

        ``approved`` is set only by the ToolRPC execute path (durable approval
        already verified); a direct caller stays subject to a kernel QUEUE.
        ``replaces``: the bytes the new content was made from; a file that holds
        others by now is left as it is.
        """
        content = args.get("content")
        if not isinstance(content, str):
            return {"ok": False, "reason": "bad_content"}
        data = content.encode("utf-8")
        if len(data) > self.max_bytes:
            return {"ok": False, "reason": "too_large"}
        lsp = self._lsp_target(args.get("path"))
        if lsp is None:
            result = await self._mutate(args.get("path"), "write", data, approved=approved, replaces=replaces)
        else:
            # H564/H597: baseline the running language server, write, re-query, and hand
            # the model only the diagnostics its own edit introduced. The baseline (and
            # so any server start) happens only once the write has passed its contract,
            # kernel and approval checks — inside _mutate, just before the effect. Any
            # failure on the server's side leaves the write's own result as it was.
            from .codeintel.lsp import manager as lsp_manager

            target, root = lsp
            tickets: list[Any] = []

            async def baseline() -> None:
                try:
                    old_text = await asyncio.to_thread(_lsp_old_text, target)
                    if old_text is not False:
                        tickets.append(await lsp_manager.get_manager().before_edit(target, old_text, root))
                except Exception:
                    logger.warning("language-server baseline failed", exc_info=True)

            result = await self._mutate(args.get("path"), "write", data, approved=approved,
                                        before_effect=baseline, replaces=replaces)
            ticket = tickets[0] if tickets else None
            if ticket is not None and result.get("ok") is True:
                try:
                    report = await lsp_manager.get_manager().after_edit(ticket, content)
                except Exception:
                    logger.warning("language-server diagnostics failed", exc_info=True)
                    report = {"server": ticket.server, "status": "unavailable", "reason": "internal_error",
                              "notice": lsp_manager.NOTICE}
                result["lsp_diagnostics"] = report
                if report.get("new") or report.get("other_files"):
                    # Third-party text: the loop fences a declared-tainted result as data.
                    result["tainted"] = True
        if result.get("ok") is True:
            # H507: warn-only — the model reads what it just wrote that looks dangerous.
            from .code_guidance import result_fields

            try:
                result.update(result_fields(str(result.get("path") or args.get("path") or ""), content))
            except Exception:
                logger.warning("code guidance for a file write failed", exc_info=True)
        return result

    async def patch_file(self, args: Mapping[str, Any], *, approved: bool = False) -> dict:
        """H304 — targeted find-and-replace / V4A patch with unified diff & syntax check."""
        try:
            target = self.scope.resolve(args.get("path"))
        except FileScopeError as exc:
            return {"ok": False, "reason": exc.reason}
        planned = await asyncio.to_thread(self._plan_patch, target, args)
        if isinstance(planned, dict):
            return planned
        raw_bytes, original, applied = planned
        result = await self.write_file({"path": str(target), "content": applied.text}, approved=approved,
                                       replaces=raw_bytes)
        if result.get("ok") is True:
            loose = [name for name in dict.fromkeys(applied.strategies) if name != "exact"]
            result["op"] = "patch"
            result["replacements"] = applied.replacements
            result["fuzzy_matched"] = bool(loose)
            result["matched_lines"] = [list(span) for span in applied.lines[:20]]
            if loose:
                result["matched_by"] = loose
                result["match_note"] = "The text was found " + "; ".join(STRATEGIES[name] for name in loose) + "."
            elif note := depth_note(applied):
                result["match_note"] = note
            result["diff"] = await asyncio.to_thread(_unified_diff_preview, target.name, original, applied.text)
            result.update(await asyncio.to_thread(_post_edit_syntax_check, target, applied.text))
        return result

    def _plan_patch(self, target: Path, args: Mapping[str, Any]) -> tuple[bytes, str, Applied] | dict:
        """The file as it is and as the edit would leave it, or the refusal. Writes nothing."""
        if not target.exists():
            return {"ok": False, "reason": "not_found"}
        if not target.is_file():
            return {"ok": False, "reason": "not_a_file"}
        try:
            raw_bytes = target.read_bytes()
        except OSError as exc:
            return {"ok": False, "reason": "io_error", "detail": exc.__class__.__name__}
        if len(raw_bytes) > self.max_bytes:
            return {"ok": False, "reason": "too_large"}
        try:
            original = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return {"ok": False, "reason": "not_utf8"}
        try:
            if isinstance(args.get("patch"), str):
                _check_patch_files(args["patch"], str(target), resolved=True)
            return raw_bytes, original, apply_edits(original, _patch_edits(args))
        except ValueError as exc:
            detail = getattr(exc, "detail", "")
            return {"ok": False, "reason": str(exc) or "bad_patch", **({"detail": detail} if detail else {})}

    def patch_outlook(self, args: Mapping[str, Any]) -> str | None:
        """What the owner cannot see in a waiting ``file_patch`` request: that its text is not
        exactly the file's, that new lines are moved to its depth, or that the edit would be
        refused as the file is now. No text of the file is in it."""
        try:
            target = self.scope.resolve(args.get("path"))
        except FileScopeError:
            return None                 # another worker's folder: not this hub's to say
        planned = self._plan_patch(target, args)
        if isinstance(planned, dict):
            return f"As the file is now, this edit would be refused ({planned['reason']}). {planned.get('detail', '')}".strip()
        return _applied_note(planned[2])

    def _lsp_target(self, raw_path: object) -> tuple[Path, Path] | None:
        """``(target, scope root)`` when a language server could check this write; None (no
        cost, nothing started) when LSP is off or nothing serves the file's type.
        Refusals are left for :meth:`_mutate` to report."""
        from .codeintel.lsp import manager as lsp_manager
        from .codeintel.lsp.registry import candidates_for

        if not lsp_manager.enabled():
            return None
        try:
            target = self.scope.resolve(raw_path)
        except FileScopeError:
            return None
        root = self.scope.root_for(target)
        if root is None or target == root or not candidates_for(target):
            return None
        if lsp_manager.get_manager().server_for(target) is None:
            return None
        return target, root

    async def delete_file(self, args: Mapping[str, Any], *, approved: bool = False) -> dict:
        return await self._mutate(args.get("path"), "delete", b"", approved=approved)

    async def _mutate(self, raw_path: object, op: str, data: bytes, *, approved: bool,
                      before_effect: Callable[[], Awaitable[None]] | None = None,
                      replaces: bytes | None = None) -> dict:
        try:
            target = self.scope.resolve(raw_path)
        except FileScopeError as exc:
            return {"ok": False, "reason": exc.reason}
        root = self.scope.root_for(target)
        if root is None or target == root:
            return {"ok": False, "reason": "outside_scope"}
        if self.write_scope is not None:
            wroot = self.write_scope.root_for(target)
            if wroot is None or target == wroot:
                return {"ok": False, "reason": "outside_scope"}
        # G17: the owner's hook definitions are written only by the hooks store, behind an
        # approval card. No model file write may create or change one, whatever the roots.
        from .hooks.store import is_store_path

        if is_store_path(target) or is_store_path(os.path.join(str(root), str(raw_path or ""))):
            self._record("file.hooks_store_protected", f"{op} {target}", ok=False)
            return {"ok": False, "reason": "hooks_store_protected"}
        attempt_id: str | None = None
        target_key = hashlib.sha256(str(target).encode('utf-8')).hexdigest()
        reported: list[bool] = []

        def _result(result: dict, path: Path, operation: str, outcome: str, *,
                    verified: bool = False) -> dict:
            return _mutation_result(result, path, operation, outcome,
                                    attempt_id=attempt_id or uuid.uuid4().hex, verified=verified,
                                    record=not reported)

        from .file_checkpoint_history import (
            HISTORY_SUPPORTED,
            CapturedPreimage,
            CheckpointRefusal,
        )

        def _snapshot() -> Snapshot | CapturedPreimage | str:
            try:
                if HISTORY_SUPPORTED:
                    return self.history.capture_preimage(target, root, op=op)
                # Windows has no dirfd/no-follow effect path in this first
                # H011 unit. Preserve ordinary governed FileTools behavior,
                # explicitly leaving searchable history unsupported there.
                if target.exists() and not target.is_file():
                    return "not_a_file"
                if op == "delete" and not target.exists():
                    return "not_found"
                return self.snapshots.take(target)
            except CheckpointRefusal as exc:
                return exc.reason
            except ValueError as exc:
                return str(exc) or "snapshot_failed"

        try:
            captured = await asyncio.to_thread(_snapshot)
        except OSError as exc:
            return _result(
                {"ok": False, "reason": "snapshot_failed", "detail": exc.__class__.__name__},
                target, op, "refused",
            )
        if isinstance(captured, str):
            return _result({"ok": False, "reason": captured}, target, op, "refused")
        identity = (captured.root_dev, captured.root_ino) if isinstance(
            captured, CapturedPreimage
        ) else None
        snap = captured.snapshot if isinstance(captured, CapturedPreimage) else captured
        if replaces is not None and (not snap.existed or snap.blob_sha != hashlib.sha256(replaces).hexdigest()):
            # A patch keeps the rest of the file as it was read; written over a newer text it
            # would take that text back without a word.
            return _result({
                "ok": False, "reason": "changed_since_read", "snapshot_ref": snap.ref,
                "detail": "The file changed while the patch was applied, so nothing was written. "
                          "Read it again and send the patch once more.",
            }, target, op, "refused")

        payload = {
            "kind": KIND,
            "op": op,
            "path": str(target),
            "root": str(root),
            "bytes": len(data),
            "max_bytes": self.max_bytes,
            "snapshot_ref": snap.ref,
        }
        decision = FILE_WRITE_CONTRACT.evaluate(payload, now=time.time())
        if not decision.admissible:
            reason = decision.reason or "contract_denied"
            self._record("file.contract_denied", f"{op} {target}: {reason}", ok=False)
            return _result(
                {"ok": False, "reason": reason, "snapshot_ref": snap.ref},
                target, op, "refused",
            )

        # H506 — does this write steer a future run? Checked on both the resolved
        # target and the name the caller spelled, because a symlink can hide one
        # behind the other in either direction (see :func:`_requested_name`).
        # Carried in the payload so the kernel decides *knowing* that.
        labels = instruction_labels(target.name, _requested_name(raw_path))
        steers = labels is not None
        payload["steers_future_runs"] = steers

        denied = self._authorize(op, target, payload, approved=approved)
        if denied is not None:
            self._record("file.kernel_denied", f"{op} {target}: {denied}", ok=False)
            return _result(
                {"ok": False, "reason": denied, "snapshot_ref": snap.ref},
                target, op, "refused",
            )
        # A floor on *this API surface*, for any caller that reaches write_file /
        # delete_file directly: such a call must say ``approved=True`` for an
        # instruction file, whatever the kernel says and whether or not it is on.
        # It sits after the kernel so a DENY keeps its own, more informative reason.
        #
        # Scope, plainly: the shipped ToolRPC path passes this floor by design —
        # :func:`register_file_tools`' closures run only from
        # :meth:`ToolRPCServer.execute`, i.e. only after the owner decided the card,
        # and they pass ``approved=True``. What makes the class distinct *there* is
        # the classifier: the card names the class (see
        # :meth:`FileTools.classify_mutation`) and ``execute`` refuses a call whose
        # approved card did not carry it. This floor is the belt for a future
        # in-process caller, not the braces the owner sees.
        if steers and not approved:
            self._record("file.instruction_floor", f"{op} {target}", ok=False)
            return _result({
                "ok": False,
                "reason": "approval_required",
                "class": INSTRUCTION_CLASS,
                "snapshot_ref": snap.ref,
            }, target, op, "refused")

        if before_effect is not None:
            # H564: the language-server baseline, only now that every fence has passed.
            await before_effect()

        # The distinct physical attempt begins only after the existing contract,
        # Kernel and approval fences passed; the history worker rechecks scope
        # again at its no-follow effect boundary.
        attempt_id = uuid.uuid4().hex
        from .skills.mutation_ledger import SkillLedgerError, file_changes

        def recorded(effect: Callable[..., Any], *effect_args: Any, **effect_kwargs: Any) -> None:
            # H346: a file of an installed skill changes inside an entry of the skill ledger,
            # whose undo returns it. Any other path is not its business.
            with file_changes([target], f"file_{op}", actor=current_tool_actor() or self.agent):
                effect(*effect_args, **effect_kwargs)

        try:
            if HISTORY_SUPPORTED:
                from .turn_outcome import file_execution_turn, record_file_mutation_result

                verification: list[bool] = []
                def observed(outcome):
                    reported.append(True)
                    record_file_mutation_result(target_key, op, outcome, attempt_id)

                await asyncio.to_thread(recorded, self.history.apply_mutation, target, root, snap, op, data,
                                        expected_root=identity,
                                        tool_turn=file_execution_turn() or current_tool_turn(),
                                        verification=verification,
                                        observed=observed)
            else:
                def _legacy_apply() -> None:
                    if op == "delete":
                        target.unlink()
                    else:
                        _atomic_write(target, data, mode=snap.mode if snap.existed else 0o644)

                await asyncio.to_thread(recorded, _legacy_apply)
        except SkillLedgerError as exc:
            # Raised before the effect only: what the ledger cannot keep is not changed.
            self._record(f"file.{op}", f"{target}: ledger_unavailable", ok=False)
            return _result(
                {"ok": False, "reason": "ledger_unavailable", "detail": exc.reason, "snapshot_ref": snap.ref},
                target, op, "refused",
            )
        except FileScopeError as exc:
            # Scope resolution in apply_mutation precedes its byte effect.
            return _result(
                {"ok": False, "reason": exc.reason, "snapshot_ref": snap.ref},
                target, op, "refused",
            )
        except Exception as exc:
            if isinstance(exc, CheckpointRefusal):
                # These exact fences run before effect_started. Its other
                # refusals include effect_state_incomplete after possible I/O.
                pre_effect = {"root_changed", "path_changed", "snapshot_changed",
                              "changed_since_snapshot"}
                failed = {"ok": False, "reason": exc.reason, "snapshot_ref": snap.ref}
                cause = exc.__cause__
                if exc.reason not in pre_effect and cause is not None:
                    while cause.__cause__ is not None:      # the parent folder's guard wraps what failed once more
                        cause = cause.__cause__
                    # "Unknown" alone cannot be acted on: keep which step failed and how.
                    logger.warning("a file change has an unknown outcome: %s", target, exc_info=cause)
                    code = errno.errorcode.get(getattr(cause, "errno", None))
                    failed["detail"] = " ".join(filter(None, (cause.__class__.__name__, code)))
                return _result(failed, target, op, "refused" if exc.reason in pre_effect else "unknown")
            if not isinstance(exc, OSError):
                logger.warning("file checkpoint capture failed closed: %s", target,
                               exc_info=True)
                return _result(
                    {"ok": False, "reason": "checkpoint_failed", "snapshot_ref": snap.ref},
                    target, op, "unknown",
                )
            self._record(f"file.{op}", f"{target}: io_error", ok=False)
            return _result({
                "ok": False, "reason": "io_error", "detail": exc.__class__.__name__,
                "snapshot_ref": snap.ref,
            }, target, op, "unknown")
        self._record(f"file.{op}", str(target), ok=True, snapshot_ref=snap.ref)
        if op == "delete":
            from .codeintel.lsp.manager import disk_changed

            disk_changed([target])
        return _result({
            "ok": True,
            "op": op,
            "path": str(target),
            "bytes": len(data),
            "existed": snap.existed,
            "snapshot_ref": snap.ref,
        }, target, op, "applied", verified=bool(HISTORY_SUPPORTED and verification and verification[0]))

    def _authorize(self, op: str, target: Path, payload: dict, *, approved: bool) -> str | None:
        """Ask the injected kernel hook. Returns a refusal reason or ``None``."""
        if self._authorizer is None:
            return None
        from agents.core.action_origin import current_action_origin
        from agents.core.kernel import Action, Verdict, kernel_enabled

        if not kernel_enabled():
            # Same default-off shape as ToolRPCServer._kernel_denial: the hook is
            # bound at boot but consulted only once JARVIS_ACTION_KERNEL is on.
            return None
        action = Action(
            kind=KIND, agent=self.agent, title=f"file {op} {target.name}",
            payload={
                k: payload[k]
                for k in ("op", "path", "bytes", "snapshot_ref", "steers_future_runs")
            },
            origin=current_action_origin(),
        )
        try:
            decision = self._authorizer(action)
        except Exception:
            logger.warning("file tools kernel hook failed closed", exc_info=True)
            return "kernel_error"
        verdict = getattr(decision, "verdict", None)
        if verdict is Verdict.DENY:
            reason = getattr(decision, "reason", "") or "denied"
            return f"kernel_denied:{reason}"
        if verdict is Verdict.QUEUE and not approved:
            return "approval_required"
        if verdict not in (Verdict.GRANT, Verdict.QUEUE):
            return "kernel_error"
        return None

    # ── rollback ─────────────────────────────────────────────────────────────

    def restore_snapshot(self, ref: object) -> bool:
        """Put the file back exactly as the snapshot recorded it (or remove it
        when it did not exist). Refuses unknown/tampered refs and any path that
        is no longer inside the scope. Synchronous: the manifest rollback hook
        may be called from the executor's thread."""
        if not _is_ref(ref):
            return False
        snap = self.snapshots.load(str(ref))
        if snap is None:
            return False
        try:
            target = self.scope.resolve(snap.path)
        except FileScopeError:
            self._record("file.restore", f"{snap.path}: outside_scope", ok=False)
            return False
        if str(target) != snap.path:
            return False
        from .skills.mutation_ledger import SkillLedgerError, file_changes

        try:
            with file_changes([target], "rollback", actor="owner"):
                restored = self._put_back(snap, target)
            if restored:
                from .codeintel.lsp.manager import disk_changed

                disk_changed([target])                  # H597: it still holds the rolled-back text
            return restored
        except SkillLedgerError as exc:
            logger.warning("file snapshot restore refused: the skill it belongs to could not be recorded (%s)",
                           exc.reason)
            self._record("file.restore", f"{target}: ledger_unavailable", ok=False)
            return False

    def _put_back(self, snap: Snapshot, target: Path) -> bool:
        ref = snap.ref
        try:
            if not snap.existed:
                if target.exists():
                    if not target.is_file():
                        return False
                    target.unlink()
                self._record("file.restore", str(target), ok=True, snapshot_ref=str(ref))
                return True
            data = self.snapshots.blob(snap)
            if data is None:
                return False
            if target.exists() and not target.is_file():
                return False
            _atomic_write(target, data, mode=snap.mode or 0o644)
        except OSError:
            logger.warning("file snapshot restore failed: %s", ref, exc_info=True)
            return False
        self._record("file.restore", str(target), ok=True, snapshot_ref=str(ref))
        return True

    # ── preflights (bound to this scope) ─────────────────────────────────────

    def classify_mutation(self, args: Mapping[str, Any]) -> dict[str, Any] | None:
        """H506 — the class labels for a ``file_write`` / ``file_delete`` call.

        Registered as the ToolRPC ``classifier`` for both gated tools, so it runs at
        *intake* (stamping the owner's approval card) and again at *execution*
        (where a mismatch against the approved card refuses the call). It is a pure
        look at the arguments: no bytes move, nothing is authorized here.

        Both symlink directions are covered, as in :meth:`_mutate`: the name the
        caller spelled, and — best effort, because intake must not fail on a path
        that has not been validated yet — the name it resolves to.
        """
        raw_path = (args or {}).get("path")
        names: list[object] = [_requested_name(raw_path)]
        resolved: list[str] = []
        # An unresolvable path is the preflight's refusal to make, not ours — but the
        # spelled name has already been checked, so nothing in the class slips past.
        with contextlib.suppress(FileScopeError, OSError, ValueError):
            target = self.scope.resolve(raw_path)
            names.append(target.name)
            resolved.append(str(target))
        classed = instruction_labels(*names)
        # H507: code-pattern warnings ride on the same card. They never set a class, so
        # the approval stays bound to what H506 classes the write as. The file the write
        # lands on is scanned too, as the write result scans it (review-H507 F4).
        content = (args or {}).get("content")
        if not isinstance(raw_path, str) or not isinstance(content, str):
            return classed
        from .code_guidance import labels as code_labels

        warned = code_labels(raw_path, content, *resolved)
        if warned is None:
            return classed
        if classed is None:
            return warned
        notice = f"{classed['notice']}; {warned['notice']}"[:200]
        return {**warned, **classed, "notice": notice}

    def preflight(self, name: str) -> Callable[[dict], Mapping]:
        spec = FILE_TOOL_SPECS[name]
        shape = spec["preflight"]

        def _bound(args: dict) -> Mapping:
            if name in ("file_write", "file_patch", "file_delete"):
                return self._preflight_mutation(name, shape, args)
            clean = dict(shape(args))
            path = clean.get("path")
            if path is None and name in ("file_list", "file_search"):
                return clean
            # Only file_read has the spill door (H661); every other tool is held to
            # the owner's roots exactly as before.
            resolve = self._resolve_read if name == "file_read" else self.scope.resolve
            try:
                resolve(path)
            except FileScopeError as exc:
                raise ToolRPCValidationError(exc.reason) from None
            if name == "file_write" and len(clean["content"].encode("utf-8")) > self.max_bytes:
                raise ToolRPCValidationError("too_large")
            return clean

        return _bound

    def _preflight_mutation(self, name: str, shape: Callable[[dict], Mapping], args: dict) -> Mapping:
        """G11 review B1 — the card names the exact file that is written.

        A gated write is approved in a turn and executed later by the autonomy worker,
        outside any turn. A relative path used to be stored as the model spelled it and
        resolved again at execution against whatever scope was current there, so a turn
        bound to a tree (an editor's folder, a ``/worktree new`` session) could show the
        owner ``<tree>/a.txt`` and write ``<first root>/a.txt``. Now the path is resolved
        once, at intake, in the turn's own scope and stored **absolute**; the tree the turn
        was bound to is stored beside it (``tree``), and an execution outside any binding
        is held to that tree again: a path that is no longer inside it is refused. A
        ``tree`` a caller supplies only ever narrows (it must lie inside the scope), and
        inside a bound turn the binding wins.
        """
        from . import worktrees

        raw = dict(args)
        recorded = raw.pop("tree", None)
        clean = dict(shape(raw))
        bound = worktrees.bound_tree()
        scope = self.scope
        tree: Path | None = bound
        if bound is None and recorded is not None:
            if not isinstance(recorded, str) or not recorded or "\x00" in recorded:
                raise ToolRPCValidationError("outside_scope")
            candidate = Path(recorded)
            try:
                resolved_tree = candidate.resolve(strict=True)
            except (OSError, RuntimeError):
                raise ToolRPCValidationError("outside_scope") from None
            if (not candidate.is_absolute() or not resolved_tree.is_dir()
                    or scope.root_for(resolved_tree) is None):
                raise ToolRPCValidationError("outside_scope")
            tree, scope = resolved_tree, FileScope([resolved_tree])
        try:
            target = scope.resolve(clean.get("path"))
        except FileScopeError as exc:
            raise ToolRPCValidationError(exc.reason) from None
        if tree is not None and target != tree and tree not in target.parents:
            raise ToolRPCValidationError("outside_scope")
        if self.write_scope is not None:
            wroot = self.write_scope.root_for(target)
            if wroot is None or target == wroot:
                raise ToolRPCValidationError("outside_scope")
        # Stored as the absolute *spelling* (lexical, not symlink-followed): the name the
        # caller wrote still classes the card (H506), and the scope re-resolves it at
        # execution exactly as here.
        spelled = Path(_here(clean["path"])).expanduser()
        if not spelled.is_absolute():
            spelled = scope.roots[0] / spelled
        clean["path"] = os.path.normpath(str(spelled))
        if tree is not None:
            clean["tree"] = str(tree)
        if name == "file_write" and len(clean["content"].encode("utf-8")) > self.max_bytes:
            raise ToolRPCValidationError("too_large")
        if name == "file_patch" and not checking_a_card():
            self._refuse_repeated_text(target, clean)
        return clean

    def _refuse_repeated_text(self, target: Path, args: Mapping[str, Any]) -> None:
        """H304: an edit whose text stands in several places is sent back in the turn that asks for
        it, not put before the owner first. A card runs later, so it is checked again then."""
        try:
            if not target.is_file() or target.stat().st_size > min(self.max_bytes, _MAX_INTAKE_LOOK):
                return
            text = target.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            return
        try:
            refuse_repeated(text, _patch_edits(args))
        except PatchRefused as exc:
            raise ToolRPCValidationError(str(exc), detail=exc.detail) from None

    def _record(self, action: str, why: str, **meta) -> None:
        if self._audit is None:
            return
        try:
            if hasattr(self._audit, "record"):
                self._audit.record(actor="file_tools", action=action, why=why, metadata=meta)
            elif hasattr(self._audit, "log"):
                self._audit.log({"event": action, "why": why, **meta})
        except Exception:
            logger.debug("file tools audit sink failed", exc_info=True)


#: Said beside a page of a file that is no text and no document Nerva knows.
_NOT_TEXT = ("this file is not UTF-8 text: the content is its bytes read as letters, so letters in it are wrong or "
             "missing. A text file in another encoding has to be saved as UTF-8 first")


def _no_text(target: Path, content: str) -> bool:
    return "\x00" in content or "\ufffd" in content and document_reading.not_utf8(target)


def _unsupported(why: document_reading.Unsupported) -> dict:
    """A document that no reader here takes, named instead of handed over as letters (H444, H576)."""
    return {"ok": False, "reason": "unsupported_document", "format": why.format,
            "detail": f"{why}. raw=true returns its bytes"}


_BAD_PAGES = "pages is one number or a range, such as 3, 3-7 or 3- (to the end), and not for raw=true"


def _no_pages(what: str) -> dict:
    return {"ok": False, "reason": "no_pages",
            "detail": f"{what} has no numbered pages, slides, sheets, cells or chapters: read it by lines with line_offset"}


def _parser_available(suffix: str) -> bool:
    import importlib.util

    if suffix not in _DOCUMENT_PARSERS:
        return False
    module = _DOCUMENT_PARSERS[suffix]
    if module is None:
        return True
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _utf8_page_end(data: bytes, *, allow_empty: bool = False) -> int:
    """How much of *data* to keep so a page never ends inside a UTF-8 character.

    A byte page cut through a multi-byte character decodes as a replacement mark at
    the end of one page and another at the start of the next, so a reader paging a
    perfectly good file reassembles a corrupted one. Dropping the incomplete tail
    moves those bytes to the next page instead. Never returns 0: a page too small for
    one whole character keeps the fragment rather than stall the reader at the same
    offset forever — unless *allow_empty*, for a caller whose next page starts
    elsewhere anyway (a line page moves on to the next line), which then gets 0.
    """
    size = len(data)
    for back in range(1, min(4, size) + 1):
        byte = data[size - back]
        if byte & 0xC0 == 0x80:  # a continuation byte: keep looking for the lead
            continue
        if 0xF0 <= byte <= 0xF7:
            needed = 4
        elif 0xE0 <= byte <= 0xEF:
            needed = 3
        elif 0xC0 <= byte <= 0xDF:
            needed = 2
        else:
            needed = 1
        if needed > back and (size - back > 0 or allow_empty):
            return size - back
        return size
    return size


def _line_window_args(args: Mapping[str, Any]) -> tuple[int, int] | str | None:
    """``(first_line, line_count)`` when the read asks for a line window, ``None`` for
    a byte page, or the refusal reason. A window and a byte ``offset`` together are
    refused (``bad_window``): the two count different things, and silently picking
    one would return a page labelled as the other. ``offset: 0`` is the absent offset
    (the start of the file, which every read-back recipe names), not a conflict.
    ``line_numbers: true`` or a ``max_line_chars`` alone is a window too (H303): both
    describe lines, so they start one at line 1 with the default limit."""
    has_start = args.get("line_offset") is not None
    has_limit = args.get("line_limit") is not None
    has_format = args.get("line_numbers") is True or args.get("max_line_chars") is not None
    if not has_start and not has_limit and not has_format:
        return None
    offset = args.get("offset")
    if offset is not None and not (type(offset) is int and offset == 0):
        return "bad_window"
    start = args.get("line_offset", 1) if has_start else 1
    count = args.get("line_limit") if has_limit else DEFAULT_LINE_LIMIT
    if isinstance(start, bool) or not isinstance(start, int) or not 1 <= start <= MAX_OFFSET:
        return "bad_line_offset"
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= MAX_LINE_LIMIT:
        return "bad_line_limit"
    return start, count


def _lines_read(target: Path, args: Mapping[str, Any], answer: Any) -> tuple[int, int] | None:
    """The lines of the file a read is about. The text taken out of a document has lines of its own."""
    if answer is None:
        window = _line_window_args(args)
        if not isinstance(window, tuple) or args.get("pages") is not None or target.suffix.lower() in DOCUMENT_SUFFIXES:
            return None
        return window[0], window[0] + window[1] - 1
    if not isinstance(answer, Mapping) or answer.get("extracted") is True:
        return None
    first, count = answer.get("line_offset"), answer.get("lines")
    return (first, first + count - 1) if type(first) is int and type(count) is int and count > 0 else None


def _changed_lines(before: str, after: str) -> tuple[int, int]:
    """The first and the last line of *before* that *after* does not have in that place."""
    old, new = before.split("\n"), after.split("\n")
    room = min(len(old), len(new))
    top = next((i for i in range(room) if old[i] != new[i]), room)
    tail = next((i for i in range(room - top) if old[-1 - i] != new[-1 - i]), room - top)
    return min(top + 1, len(old)), max(min(top + 1, len(old)), len(old) - tail)


def _line_format_args(args: Mapping[str, Any]) -> dict[str, Any] | str:
    """How a line window is rendered (H303): ``numbered`` (``line_numbers``) and
    ``line_cap`` (``max_line_chars``, or :data:`DEFAULT_LINE_CHARS` for numbered output,
    or ``None`` for a plain window) — or the refusal reason. The result feeds
    :func:`_line_page` by keyword; for a byte page it is unused."""
    numbered = args.get("line_numbers")
    if numbered is None:
        numbered = False
    elif not isinstance(numbered, bool):
        return "bad_flag"
    cap = args.get("max_line_chars")
    if cap is None:
        cap = DEFAULT_LINE_CHARS if numbered else None
    elif isinstance(cap, bool) or not isinstance(cap, int) or not MIN_LINE_CHARS <= cap <= MAX_LINE_CHARS:
        return "bad_max_line_chars"
    return {"numbered": numbered, "line_cap": cap}


_LINE_CHUNK = 65536


@dataclass(frozen=True)
class _Line:
    """One line as :func:`_read_line` saw it: the first bytes kept, its full length in
    bytes and in characters (the newline included), and the newline it ended with
    (``b""`` at end of input)."""

    kept: bytes
    length: int
    chars: int
    newline: bytes


def _read_line(stream: Any, keep: int) -> _Line | None:
    """One line from *stream* (with its ``\n``): the first *keep* bytes of it and its
    full size, or ``None`` at end of input. A line longer than *keep* is still
    consumed to its end, so the stream always stands at the next line; characters are
    counted on the way (UTF-8 lead bytes), so a cut line can say how much it dropped
    without being held in memory."""
    kept = bytearray()
    length = 0
    chars = 0
    tail = b""
    while True:
        chunk = stream.readline(_LINE_CHUNK)
        if not chunk:
            if not length:
                return None
            break
        length += len(chunk)
        chars += len(chunk.translate(None, _UTF8_CONTINUATION))
        if len(kept) < keep:
            kept += chunk[:keep - len(kept)]
        tail = (tail + chunk[-2:])[-2:]
        if chunk.endswith(b"\n"):
            break
    newline = b"\r\n" if tail.endswith(b"\r\n") else b"\n" if tail.endswith(b"\n") else b""
    return _Line(bytes(kept), length, chars, newline)


def _cap_line(line: _Line, cap: int) -> tuple[bytes, int]:
    """*line* under the per-line cap (H303): its own bytes when it holds at most *cap*
    characters (newline aside), else its first *cap* characters, the
    :data:`LINE_CUT_MARKER` and a newline. The second value is how many characters
    were dropped (0 when none). The caller kept at least ``cap * 4 + 2`` bytes, so a
    line kept only in part is always longer than the cap."""
    text_chars = line.chars - len(line.newline)
    if text_chars <= cap:
        return line.kept, 0
    head = line.kept.decode("utf-8", errors="replace")[:cap]
    dropped = text_chars - cap
    return (head + LINE_CUT_MARKER.format(more=dropped) + "\n").encode("utf-8"), dropped


def _line_page(stream: Any, start: int, count: int, *, budget: int,
               total_lines: int | None = None, numbered: bool = False,
               line_cap: int | None = None) -> dict:
    """A page of up to *count* whole lines starting at line *start* (1-based), never
    more than *budget* bytes (H444).

    A line that would overflow the budget ends the page before it, and
    ``next_line_offset`` names it. A first line bigger than the whole budget comes
    back cut (``line_truncated``) with ``line_byte_offset`` — where that line starts —
    so the rest of it is reachable through the byte ``offset``; the next page then
    starts at the following line. ``total_lines`` is present once the end is known.

    H303 — with *numbered*, every line is prefixed by its number, right-aligned to the
    widest number the window can reach, and a tab (``cat -n``); the prefix counts
    against the budget. With *line_cap*, a line longer than that many characters is
    rendered by :func:`_cap_line` before the budget is applied, so it is one line of
    the page like any other and the paging stays exact (``lines_cut`` counts them).
    """
    line = 1
    while line < start:
        if _read_line(stream, 0) is None:
            break
        line += 1
    width = len(str(start + count - 1)) if numbered else 0
    out = bytearray()
    returned = 0
    lines_cut = 0
    line_truncated = False
    line_byte_offset: int | None = None
    more = True
    while returned < count:
        position = stream.tell()
        prefix = f"{start + returned:>{width}}\t".encode() if numbered else b""
        room = budget - len(out) - len(prefix)
        keep = line_cap * 4 + 2 if line_cap is not None else room + 1
        item = _read_line(stream, max(keep, 1))
        if item is None:
            more = False
            break
        body = item.kept
        length = item.length
        if line_cap is not None:
            body, dropped = _cap_line(item, line_cap)
            length = len(body)
            lines_cut += 1 if dropped else 0
        if length > room:
            if returned == 0:
                # Nothing fits whole: the page holds what it can of this one line (at
                # least one byte after the prefix, so the reader never stalls here).
                cut = body[:max(room, 1)]
                out += prefix
                out += cut[:_utf8_page_end(cut, allow_empty=True)] if len(cut) < length else cut
                returned = 1
                line_truncated = True
                line_byte_offset = position
            else:
                stream.seek(position)
            break
        out += prefix + body
        returned += 1
    if more:
        more = bool(stream.read(1))
    if not more and total_lines is None:
        total_lines = (line - 1) + returned if line == start else line - 1
    data = bytes(out)
    fields: dict[str, Any] = {
        "content": data.decode("utf-8", errors="replace"),
        "bytes": len(data),
        "line_offset": start,
        "lines": returned,
        "truncated": more,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    if more:
        fields["next_line_offset"] = start + returned
    if total_lines is not None:
        fields["total_lines"] = total_lines
    if line_truncated:
        fields["line_truncated"] = True
        fields["line_byte_offset"] = line_byte_offset
    if numbered:
        fields["line_numbers"] = True
    if line_cap is not None:
        fields["max_line_chars"] = line_cap
        fields["lines_cut"] = lines_cut
    return fields


def _page(data: bytes, *, offset: int, total: int) -> dict:
    """The page fields every read shares: what was returned, and where the rest is.

    ``truncated`` keeps its meaning — more of the file follows what was returned —
    and ``next_offset`` is present exactly when it is true, so "pass next_offset back
    as offset until it is absent" reads the whole file and stops.
    """
    end = offset + len(data)
    if end < total:
        data = data[:_utf8_page_end(data)]
        end = offset + len(data)
    fields: dict[str, Any] = {
        "content": data.decode("utf-8", errors="replace"),
        "bytes": len(data),
        "offset": offset,
        "truncated": end < total,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    if end < total:
        fields["next_offset"] = end
    return fields


#: H297 — the longest side, in pixels, an image a provider is sent may have: Anthropic
#: rejects the whole request over 8,000 px. A larger image is scaled down to fit.
MAX_IMAGE_SIDE = 8000
#: The most pixels file_read decodes to check an image (about 160 MB as RGBA). A file
#: past it is refused by name; ``raw=true`` still pages its bytes.
MAX_IMAGE_DECODE_PIXELS = 40_000_000
#: What file_read takes and hands on (H520): the shared reader does the rest.
_READ_IMAGE = image_source.Limits(MAX_IMAGE_BYTES, MAX_IMAGE_DECODE_PIXELS, fit=MAX_IMAGE_SIDE,
                                  animated=True)


def _image_refusal(reason: str, detail: str, **fields: Any) -> dict:
    return {"ok": False, "reason": reason, **fields,
            "detail": f"{detail}; raw=true returns a bounded byte page"}


def _read_image(target: Path, size: int) -> ToolContent | dict | None:
    """An image file as a multimodal result (H297), a bounded refusal, or ``None``.

    ``None`` means the bytes are no image, so the caller pages them as an ordinary
    file. Over :data:`~agents.core.tool_rpc.MAX_IMAGE_BYTES` the
    read is refused by name rather than cut: half an image is a corrupt image. An
    image that does not decode is refused as ``image_unreadable``; one over
    :data:`MAX_IMAGE_SIDE` on a side is scaled down to fit. A provider rejects the whole
    request for an image it cannot take, so each one is decoded here, off the event loop.
    """
    too_large = {
        "ok": False, "reason": "image_too_large", "size": size,
        "max_image_bytes": MAX_IMAGE_BYTES,
        "detail": "images are read whole up to max_image_bytes; raw=true returns a bounded byte page",
    }
    if size > MAX_IMAGE_BYTES:
        return too_large
    with target.open("rb") as handle:
        data = handle.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        return too_large
    if image_source.sniff(data) in ("", "SVG"):         # an SVG reads better as the text it is
        return None
    try:
        image = image_source.admit_now(data, _READ_IMAGE)
    except image_source.ImageRefused as refused:
        return {**_image_refusal(refused.code, str(refused), **refused.facts), "path": str(target), "size": size}
    sent, media_type = image.data, image.media_type
    dims = {"width": image.width, "height": image.height}
    if (image.width, image.height) != (image.original_width, image.original_height):
        dims |= {"original_width": image.original_width, "original_height": image.original_height}
    digest = hashlib.sha256(data).hexdigest()
    summary = f"{target.name}: {media_type} image, {image.width}x{image.height} px, {len(sent)} bytes."
    if image.original_type != media_type:
        summary += f" The file itself is {image.original_type}."
    if max(image.original_width, image.original_height) > MAX_IMAGE_SIDE:
        summary += (f" Scaled down from {image.original_width}x{image.original_height} px"
                    f" to fit the {MAX_IMAGE_SIDE} px provider limit.")
    return ToolContent(
        [ToolContent.text(summary), ToolContent.image(sent, media_type)],
        structured={"ok": True, "path": str(target), "image": True, "media_type": media_type,
                    "bytes": len(data), "size": size, "sha256": digest, **dims},
    )


@dataclass(frozen=True)
class _ParsedDocument:
    """One document's extraction, as every page of it is served (H444)."""

    text: bytes
    total_lines: int
    annotations: dict[str, Any]
    units: document_reading.Units | None = None     # its pages, slides, sheets, cells or chapters


class DocumentCache:
    """Parsed documents, keyed by ``(suffix, sha256 of the admitted input bytes)``.

    Content-keyed, so an edited file (same name, same size, same mtime or not) is a
    new key and is parsed again, and an unchanged one is parsed once however many
    pages are read. Least-recently-used entries leave first; the cache holds at most
    :data:`DOCUMENT_CACHE_ENTRIES` documents and :data:`DOCUMENT_CACHE_TEXT_BYTES` of
    extracted text (a larger document is served but not kept). Thread-safe: reads
    run in worker threads.
    """

    def __init__(self, *, max_entries: int = DOCUMENT_CACHE_ENTRIES,
                 max_text_bytes: int = DOCUMENT_CACHE_TEXT_BYTES) -> None:
        self.max_entries = max_entries
        self.max_text_bytes = max_text_bytes
        self._entries: OrderedDict[tuple[str, str], _ParsedDocument] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def get(self, key: tuple[str, str]) -> _ParsedDocument | None:
        with self._lock:
            value = self._entries.get(key)
            if value is not None:
                self._entries.move_to_end(key)
            return value

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def put(self, key: tuple[str, str], value: _ParsedDocument) -> None:
        if len(value.text) > self.max_text_bytes:
            return
        with self._lock:
            self._entries[key] = value
            self._entries.move_to_end(key)
            while (len(self._entries) > self.max_entries
                   or sum(len(v.text) for v in self._entries.values()) > self.max_text_bytes):
                self._entries.popitem(last=False)


def _too_large(size: int) -> dict:
    return {
        "ok": False,
        "reason": "document_too_large",
        "size": size,
        "max_document_bytes": MAX_DOCUMENT_BYTES,
        "detail": (
            "document extraction is limited to 50000000 bytes (50 MB); "
            "raw=true returns a bounded byte page"
        ),
    }


def _admitted_bytes(target: Path) -> bytes | int:
    """The document's bytes, read once and bounded: at most one byte past the
    ceiling is read, and a file that grew past it after it was measured comes back
    as its observed size instead, so the parser only ever sees admitted bytes."""
    with target.open("rb") as handle:
        data = handle.read(MAX_DOCUMENT_BYTES + 1)
        if len(data) > MAX_DOCUMENT_BYTES:
            return max(len(data), os.fstat(handle.fileno()).st_size)
    return data


def _count_lines(data: bytes) -> int:
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def _docx_annotations(counts: Mapping[str, int]) -> dict[str, Any]:
    """What a DOCX read says beside its text (H444): the parts it read besides body
    paragraphs (``document_parts``), the visual parts it cannot carry
    (``visual_content``) and the equations it does not extract (``coverage_warning``)."""
    annotations: dict[str, Any] = {}
    parts = {kind: counts[kind] for kind in DOCX_READ_KINDS if counts.get(kind)}
    if parts:
        annotations["document_parts"] = parts
    visual = {kind: int(counts.get(kind, 0)) for kind in DOCX_VISUAL_KINDS}
    if any(visual.values()):
        annotations["visual_content"] = {
            "reason": "docx_images",
            "detail": (
                "This document embeds images, charts, diagrams or objects. file_read "
                "returns only the text and performs no OCR: what they show is not in "
                "the content."
            ),
            **visual,
        }
    if counts.get("equations"):
        annotations["coverage_warning"] = {
            "reason": "docx_content_not_extracted",
            "detail": (
                "This document holds equations, which are not extracted: the text "
                "around them is complete, the equations themselves are missing."
            ),
            "equations": int(counts["equations"]),
        }
    return annotations


def _visual_ranges(result: DocumentExtraction, unit: str) -> dict[str, Any]:
    """The numbered parts that hold pictures, and those that are little else (H536)."""
    fields: dict[str, Any] = {}
    if result.image_pages:
        ranges = page_ranges(result.image_pages, unit=unit)
        fields = {f"{unit}s_with_images": len(result.image_pages), "ranges": ranges["ranges"],
                  "omitted_range_count": ranges["omitted_range_count"]}
    if result.mostly_image_pages:
        ranges = page_ranges(result.mostly_image_pages, unit=unit)
        fields |= {f"{unit}s_mostly_image": len(result.mostly_image_pages), "mostly_image_ranges": ranges["ranges"],
                   "omitted_mostly_image_range_count": ranges["omitted_range_count"]}
    return fields


def _structured_annotations(suffix: str, result: DocumentExtraction) -> dict[str, Any]:
    """The same for a spreadsheet, a deck, a notebook, a book or a rich text."""
    annotations: dict[str, Any] = {}
    counts, kind = result.content_counts, suffix.lstrip(".")
    if parts := {k: int(v) for k, v in counts.items() if k not in DOCX_VISUAL_KINDS and v}:
        annotations["document_parts"] = parts
    visual = {k: int(counts[k]) for k in DOCX_VISUAL_KINDS if counts.get(k)}
    ranges = _visual_ranges(result, result.unit)
    if visual or ranges:
        annotations["visual_content"] = {
            "reason": f"{kind}_images",
            "detail": ("This document holds pictures, charts or objects. file_read returns only its text and "
                       "performs no OCR: what they show is not in the content."),
            "unit": result.unit, **visual, **ranges,
        }
    if left := {k: int(v) for k, v in result.left_out.items() if v}:
        annotations["coverage_warning"] = {
            "reason": f"{kind}_content_not_extracted",
            "detail": f"Not in the content: {document_reading.left_out_words(left)}.", **left,
        }
    return annotations


def _parse_document(suffix: str, data: bytes, target: Path, *,
                    seconds: float | None = None) -> _ParsedDocument | None:
    limits = {} if seconds is None else {"max_seconds": seconds}
    stream = io.BytesIO(data)
    stream.name = str(target)  # type: ignore[attr-defined]  # what a parser error names
    if suffix == ".pdf":
        result = extract_pdf_document(stream, **limits)
    elif suffix == ".docx":
        result = extract_docx_document(stream, **limits)
    else:
        from .document_formats import extract_structured_document

        result = extract_structured_document(suffix, stream, **limits)
    if not isinstance(result, DocumentExtraction):
        return None
    annotations: dict[str, Any] = {}
    if suffix == ".pdf":
        coverage = pdf_coverage_warning(result.pages)
        if coverage is not None:
            annotations["coverage_warning"] = coverage
        if ranges := _visual_ranges(result, "page"):
            annotations["visual_content"] = {
                "reason": "pdf_pages_with_images",
                "detail": (
                    "These pages hold embedded images. file_read returns only the text "
                    "layer and performs no OCR: charts, scans and pictures on them are "
                    "not in the content."
                    + (" The pages in mostly_image_ranges are a picture or a drawing with little or no text: "
                       "do not say what the document does not mention before someone looked at them."
                       if result.mostly_image_pages else "")
                ),
                **ranges,
            }
    elif suffix == ".docx":
        annotations.update(_docx_annotations(result.content_counts))
    else:
        annotations.update(_structured_annotations(suffix, result))
    if result.stopped is not None:
        limit = ("the extracted-text ceiling" if result.stopped == "text_limit"
                 else "the extraction time budget")
        retry = ("" if result.stopped == "text_limit" else
                 " The time budget depends on load, so this result is not cached: "
                 "reading the file again parses the document again.")
        annotations["extraction_incomplete"] = {
            "reason": result.stopped,
            "unit": result.unit,
            "units_read": result.units_read,
            "units_total": result.units_total,
            "detail": (
                f"Extraction stopped at {limit} after {result.units_read} of "
                f"{result.units_total} {result.unit}s; the text ends there and is not "
                f"the whole document.{retry}"
            ),
        }
    text = result.text.encode("utf-8")
    units = document_reading.Units.of(
        result.unit, result.pages, total=result.units_total, read=result.units_read, numbers=result.unit_numbers,
        separator=result.separator) if suffix in document_reading.UNITS else None
    return _ParsedDocument(text=text, total_lines=_count_lines(text), annotations=annotations, units=units)


def _read_document(target: Path, size: int, limit: int, offset: int = 0, *,
                   cache: DocumentCache | None = None,
                   window: tuple[int, int] | None = None,
                   line_format: Mapping[str, Any] | None = None, kind: str | None = None,
                   pages: tuple[int, int | None] | None = None) -> dict:
    """Extract a bounded text page from an admitted document (one of :data:`DOCUMENT_SUFFIXES`;
    *kind* names the reader when the name of the file does not).

    ``offset`` counts bytes of the *extracted text* (UTF-8), not of the file: that is
    the text the reader was shown, so it is the only thing a page number can mean.
    ``window`` (``line_offset``, ``line_limit``) pages the same text by lines instead,
    rendered as ``line_format`` says (:func:`_line_format_args`, H303). ``pages`` (H576) first narrows
    the text to those pages, slides, sheets, cells or chapters; every offset, line and size then counts
    in that part. The answer's own ``pages`` says which parts its content covers, of how many, and which
    of them gave no text.
    ``size`` is the observed on-disk input size; refuse above 50,000,000 bytes
    before probing a parser. ``text_size`` names the extracted text's byte size.

    H444 — the parser reads the bytes admitted here (bounded, read once), never the
    path, and its result is kept in *cache* under the SHA-256 of those bytes, so the
    next page of an unchanged document is served without parsing it again
    (``cached``). Extraction runs within a text-size and time budget
    (``extraction_incomplete`` when one ran out).
    """
    if size > MAX_DOCUMENT_BYTES:
        return _too_large(size)
    suffix = kind or target.suffix.lower()
    if not _parser_available(suffix):
        return {
            "ok": False,
            "reason": "parser_missing",
            "detail": f"reading {suffix} needs the {_DOCUMENT_PARSERS[suffix]} package; raw=true returns the bytes",
        }
    data = _admitted_bytes(target)
    if isinstance(data, int):
        return _too_large(data)
    try:
        # The bytes can say that a .doc was renamed to .docx, that a password locks the file, or that a
        # .docx is a PDF.
        found = document_reading.detect(f"document{suffix}", data)
        suffix = found if found and _parser_available(found) else suffix
    except document_reading.Unsupported as why:
        return _unsupported(why)
    key = (suffix, hashlib.sha256(data).hexdigest())
    parsed = cache.get(key) if cache is not None else None
    cached = parsed is not None
    if parsed is None:
        parsed = _parse_document(suffix, data, target)
        if parsed is None:
            return {"ok": False, "reason": "extraction_failed", "detail": document_reading.why_unreadable(suffix, data) or "the file could not be parsed"}
        stop = parsed.annotations.get("extraction_incomplete", {}).get("reason")
        if cache is not None and stop != "time_limit":
            # A time-budget stop depends on machine load: caching it would serve the
            # truncated prefix to every later read. A text-budget stop is
            # deterministic and stays cached.
            cache.put(key, parsed)
    text, total_lines, units, base, covered = parsed.text, parsed.total_lines, parsed.units, 0, None
    if pages is not None:
        if units is None:
            return _no_pages(f"a {suffix} file")
        try:
            covered = units.clip(*pages)
        except ValueError as why:
            return {"ok": False, "reason": "pages_out_of_range", "detail": str(why),
                    "pages": {"unit": units.unit, "total": units.total}}
        base, end = units.bytes_of(*covered)
        text = text[base:end]
        total_lines = _count_lines(text)
    if window is not None:
        page = _line_page(io.BytesIO(text), *window, budget=limit, total_lines=total_lines,
                          **(line_format or {}))
    else:
        page = _page(text[offset:offset + limit], offset=offset, total=len(text))
        if units is not None and units.read:
            # What this page of the text covers: parts without text belong to it when they stand before
            # its start or after its end and nothing else does.
            first, last = covered or (1, units.read)
            touched = units.at(base + offset, base + offset + page["bytes"])
            if touched:
                covered = first if not offset else touched[0], last if not page["truncated"] else touched[1]
            else:
                covered = (first, last) if not offset else None
    if units is not None:
        page["pages"] = {"unit": units.unit, "total": units.total}
        if covered is not None:
            page["pages"] |= {"from": covered[0], "to": covered[1]}
            if missing := units.without_text(*covered):
                page["pages"]["without_text"] = missing
    return {
        "ok": True,
        "path": str(target),
        **parsed.annotations,
        **page,
        "size": size,
        "text_size": len(text),
        "extracted": True,
        "format": suffix.lstrip("."),
        "cached": cached,
    }


def _gitignore_dirs(root: Path) -> tuple[frozenset[str], frozenset[str]]:
    """Directories *root*'s ``.gitignore`` names plainly (H303): ``(anywhere, rooted)``.

    Only the cheap, safe subset is honoured — a line that is a directory name or path
    with no wildcard (``node_modules``, ``build/``, ``/out``, ``docs/_build``). A name
    without a ``/`` applies at any depth, one with a ``/`` only at that path below
    *root*. Patterns with wildcards are not read, and a ``.gitignore`` with a ``!``
    re-include line is not read at all (it could re-include what a plain line hides).
    Pruning is all this feeds, so a pattern it does not understand costs nothing but
    a directory being searched."""
    path = root / ".gitignore"
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_GITIGNORE_BYTES:
            return frozenset(), frozenset()
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return frozenset(), frozenset()
    anywhere: set[str] = set()
    rooted: set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("!"):
            return frozenset(), frozenset()
        if not line or line.startswith("#") or any(ch in line for ch in "*?[\\"):
            continue
        anchored = line.startswith("/") or "/" in line.rstrip("/")
        name = line.strip("/")
        if not name or name in (".", ".."):
            continue
        (rooted if anchored else anywhere).add(name)
    return frozenset(anywhere), frozenset(rooted)


def _walk_files(target: Path, root: Path, counts: dict[str, Any], *,
                skip_dirs: frozenset[str] = frozenset(),
                skip_rooted: frozenset[str] = frozenset(),
                deadline: float | None = None, max_entries: int | None = None):
    """Yield ``(path, size)`` for every regular file under *target* the read tools
    would show: symlinks are never followed (counted), secret-looking names and
    directories are pruned (counted as hidden), everything else is visited in
    sorted order so a search is deterministic.

    H303 — a directory below *target* whose name is in *skip_dirs*, or whose path below
    *root* is in *skip_rooted*, is not entered (counted as ``ignored``): the search
    tools prune dependency and build trees this way (:data:`NOISE_DIRS`, a plain
    ``.gitignore``). *target* itself is never pruned.

    Every entry the walk meets — yielded or not (a secret name, a symlink, a pruned
    directory) — counts in ``counts["entries"]``. Past *max_entries* entries, or past
    *deadline* (checked every 64 entries), the walk ends and ``counts["walk_stopped"]``
    names why (``max_files`` / ``deadline``), so a tree made only of names the read tools
    never show cannot outrun the caps the consumer applies to what is yielded."""
    if target.is_file():
        yield target, target.stat().st_size
        return

    def exhausted() -> bool:
        counts["entries"] = counts.get("entries", 0) + 1
        if max_entries is not None and counts["entries"] > max_entries:
            counts["walk_stopped"] = "max_files"
            return True
        if deadline is not None and counts["entries"] % 64 == 0 and time.monotonic() > deadline:
            counts["walk_stopped"] = "deadline"
            return True
        return False

    denied = _state_denier()    # H505: what file_read refuses by location is not walked either
    for dirpath, dirnames, filenames in os.walk(target, topdown=True, followlinks=False):
        here = Path(dirpath)
        try:
            relative = here.relative_to(root).parts
        except ValueError:
            relative = ()
        kept: list[str] = []
        for name in sorted(dirnames):
            if exhausted():
                return
            if os.path.islink(here / name):
                counts["symlink"] += 1
            elif _has_secret_part((*relative, name)) or denied(here / name):
                counts["hidden"] += 1
            elif name in skip_dirs or "/".join((*relative, name)) in skip_rooted:
                counts["ignored"] = counts.get("ignored", 0) + 1
            else:
                kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            if exhausted():
                return
            child = here / name
            if looks_secret_name(name) or denied(child):
                counts["hidden"] += 1
                continue
            try:
                info = child.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode):
                counts["symlink"] += 1
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            yield child, int(info.st_size)


def _is_word_char(char: str) -> bool:
    return bool(char) and (char.isalnum() or char == "_")


def _find_literal(hay: str, needle: str, whole_word: bool) -> int:
    """First index of *needle* in *hay* (already case-folded by the caller), or -1;
    with *whole_word* only where neither neighbour is a word character."""
    start = 0
    while True:
        index = hay.find(needle, start)
        if index < 0 or not whole_word:
            return index
        before = hay[index - 1] if index > 0 else ""
        end = index + len(needle)
        after = hay[end] if end < len(hay) else ""
        if not _is_word_char(before) and not _is_word_char(after):
            return index
        start = index + 1


def _snippet(line: str, index: int, width: int) -> str:
    """At most ``SNIPPET_CHARS`` of *line* around the match, with ellipses where cut."""
    if len(line) <= SNIPPET_CHARS:
        return line
    index = max(0, min(index, len(line)))
    half = max(0, (SNIPPET_CHARS - min(width, SNIPPET_CHARS)) // 2)
    start = max(0, index - half)
    end = min(len(line), start + SNIPPET_CHARS)
    start = max(0, end - SNIPPET_CHARS)
    out = line[start:end]
    if start > 0:
        out = "…" + out
    if end < len(line):
        out = out + "…"
    return out


def _text_lines(text: str) -> list[str]:
    """*text* as the lines a search numbers: split on ``\\n`` only (``\\r`` stripped),
    the way editors and ``file_read``'s line windows count them — not
    ``str.splitlines``, which also breaks on form feeds and Unicode separators and would
    number lines differently from both (H303)."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line[:-1] if line.endswith("\r") else line for line in lines]


def _expand_braces(glob: str, budget: int = MAX_GLOB_ALTERNATIVES) -> list[str] | None:
    """*glob* with every ``{a,b}`` alternation expanded (nesting allowed), or ``None``
    when that would give more than *budget* globs. A ``{`` with no matching ``}`` or no
    top-level comma is an ordinary character."""
    start = glob.find("{")
    while start != -1:
        depth = 0
        commas: list[int] = []
        end = start
        while end < len(glob):
            char = glob[end]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    break
            elif char == "," and depth == 1:
                commas.append(end)
            end += 1
        if end < len(glob) and commas:
            head, tail = glob[:start], glob[end + 1:]
            bounds = [start, *commas, end]
            out: list[str] = []
            for left, right in zip(bounds, bounds[1:], strict=False):
                sub = _expand_braces(head + glob[left + 1:right] + tail, budget)
                if sub is None:
                    return None
                out.extend(sub)
                if len(out) > budget:
                    return None
            return out
        start = glob.find("{", start + 1)
    return [glob]


def _compile_glob(glob: str) -> tuple[bool, tuple[str, ...]] | None:
    """``(negated, alternatives)`` for a search glob, or ``None`` when it is not one
    (H303). A leading ``!`` negates the whole glob (files that do NOT match), braces
    expand to at most :data:`MAX_GLOB_ALTERNATIVES` globs, and no alternative may be an
    absolute path or empty."""
    negated = glob.startswith("!")
    body = glob[1:] if negated else glob
    alternatives = _expand_braces(body) if body else None
    if not alternatives or any(not alt or alt.startswith("/") for alt in alternatives):
        return None
    return negated, tuple(alternatives)


def _glob_one(file: Path, target: Path, glob: str) -> bool:
    """One plain glob (``* ? [seq]``, no braces or negation) against *file*: a glob
    without ``/`` is matched against the file name, one with ``/`` against the POSIX
    path relative to *target* (``*`` crosses directories, so ``**/*.py`` and
    ``src/*.py`` both work, and a ``**/`` segment, leading or embedded, also matches at
    depth zero, as in gitignore / ripgrep globs). Case matters, as on the disk the roots name."""
    if "/" not in glob:
        return fnmatch.fnmatchcase(file.name, glob)
    try:
        relative = file.relative_to(target).as_posix()
    except ValueError:
        relative = file.name
    if relative == ".":
        relative = file.name
    return any(fnmatch.fnmatchcase(relative, variant) for variant in _zero_depth_variants(glob))


_GLOBSTAR_SEGMENT = re.compile(r"(?:(?<=/)|^)\*\*/")
_MAX_GLOBSTAR_SEGMENTS = 4


def _zero_depth_variants(glob: str) -> list[str]:
    """*glob* itself plus every spelling with some of its ``**/`` segments dropped, so
    ``src/**/*.ts`` also matches ``src/a.ts`` (a ``**/`` may span zero directories, as in
    gitignore / ripgrep globs). More than :data:`_MAX_GLOBSTAR_SEGMENTS` of them: only the
    original and the fully collapsed spelling."""
    spans = [m.span() for m in _GLOBSTAR_SEGMENT.finditer(glob)]
    if not spans:
        return [glob]
    if len(spans) > _MAX_GLOBSTAR_SEGMENTS:
        return [glob, _GLOBSTAR_SEGMENT.sub("", glob)]
    variants = []
    for mask in range(1 << len(spans)):
        out, last = [], 0
        for i, (a, b) in enumerate(spans):
            out.append(glob[last:a])
            out.append("" if mask & (1 << i) else glob[a:b])
            last = b
        out.append(glob[last:])
        variants.append("".join(out))
    return variants


def _glob_matches(file: Path, target: Path, glob: tuple[bool, tuple[str, ...]]) -> bool:
    """Whether *file* (under *target*) matches a glob compiled by :func:`_compile_glob`
    (H303): any alternative matches, inverted for a negated glob."""
    negated, alternatives = glob
    return any(_glob_one(file, target, alt) for alt in alternatives) != negated


def _regex_too_complex(pattern: str) -> bool:
    """True when *pattern* nests one unbounded repeat inside another (``(a+)+``,
    ``(\\w*)*``, ``((ab)*)+``): star height above one, the shape Python's backtracking
    ``re`` cannot bound. It is refused up front (``regex_too_complex``) as a cheap
    first line of defence; the guarantee is the killable child (:func:`_py_regex_scan`),
    because patterns such as ``(a|aa)+$`` have star height one and still backtrack
    without bound. A pattern the parser rejects is left for ``re.compile`` to name
    (``bad_regex``)."""
    try:
        from re import _parser as parser  # CPython 3.11+ (the former sre_parse)

        tree = parser.parse(pattern)
    except Exception:
        return False
    repeats = {parser.MAX_REPEAT, parser.MIN_REPEAT}
    possessive = getattr(parser, "POSSESSIVE_REPEAT", None)
    if possessive is not None:
        repeats.add(possessive)

    def subpatterns(value: Any):
        if isinstance(value, parser.SubPattern):
            yield value
        elif isinstance(value, (tuple, list)):
            for item in value:
                yield from subpatterns(item)

    def nested(items: Any, inside_unbounded: bool) -> bool:
        for op, av in items:
            if op in repeats:
                _lo, hi, sub = av
                unbounded = hi == parser.MAXREPEAT
                if unbounded and inside_unbounded:
                    return True
                if nested(sub, inside_unbounded or unbounded):
                    return True
            else:
                for sub in subpatterns(av):
                    if nested(sub, inside_unbounded):
                        return True
        return False

    return nested(tree, False)


def _portability_error(pattern: str) -> str | None:
    """Why *pattern* would silently mean something other than what a model that knows
    ripgrep, PCRE or POSIX regexes wrote, or ``None`` (H303). The engine is Python's
    ``re``, which reads these differently, so they are refused (``bad_regex``) with a
    message that says how to write what was probably meant, instead of matching
    something else:

    * a ``[`` inside a character class — a POSIX class (``[[:alpha:]]``) or a nested
      set. ``re`` silently reads a different set (and warns);
    * ``--``, ``&&``, ``~~`` or ``||`` inside a class — set operators elsewhere,
      literal characters in ``re``;
    * ``\\<`` and ``\\>`` — word boundaries elsewhere, literal characters in ``re``.
    """
    in_class = False
    i = 0
    size = len(pattern)
    while i < size:
        char = pattern[i]
        if char == "\\":
            follower = pattern[i + 1:i + 2]
            if follower in ("<", ">"):
                return (f"\\{follower} is a word boundary in other regex flavours but a literal in Python; "
                        f"write {follower} or \\b")
            i += 2
            continue
        if in_class:
            if char == "[":
                return ("a [ inside a character class (POSIX [[:alpha:]] or a nested set) is "
                        "read differently by Python than by POSIX/ripgrep; escape it as \\[ or use "
                        "\\w, \\d or a range such as a-z")
            if char in "-&~|" and pattern[i + 1:i + 2] == char:
                return (f"'{char}{char}' inside a character class is a set operator in "
                        "other regex flavours but literal in Python; escape it")
            if char == "]":
                in_class = False
            i += 1
            continue
        i += 1
        if char == "[":
            in_class = True
            if pattern[i:i + 1] == "^":
                i += 1
            if pattern[i:i + 1] == "]":
                i += 1
    return None


def _regex_source(pattern: str, whole_word: bool) -> str:
    """The regex both engines run: *pattern*, wrapped so the match has no word
    character on either side when *whole_word* (what ``grep -w`` means)."""
    return f"(?<!\\w)(?:{pattern})(?!\\w)" if whole_word else pattern


def _compile_regex(pattern: str, *, case_sensitive: bool, whole_word: bool) -> re.Pattern[str]:
    """Validate *pattern* for a regex search (H303), the check both engines share:
    ``re.error`` for a bad or non-portable regex (:func:`_portability_error`),
    ``regex_too_complex`` for star height above one, else the compiled pattern.
    ``whole_word`` requires a non-word character (or an edge) on both sides of the
    match, which is what ``grep -w`` and the literal mode mean by it."""
    problem = _portability_error(pattern)
    if problem is not None:
        raise re.error(problem)
    if _regex_too_complex(pattern):
        raise ToolRPCValidationError("regex_too_complex")
    return re.compile(_regex_source(pattern, whole_word), 0 if case_sensitive else re.IGNORECASE)


def _regex_error(pattern: object) -> str:
    """What is wrong with *pattern*, for a ``bad_regex`` refusal (``re``'s own words,
    bounded)."""
    try:
        _compile_regex(pattern if isinstance(pattern, str) else "", case_sensitive=True,
                       whole_word=False)
    except re.error as exc:
        return str(exc)[:200]
    except ToolRPCValidationError:
        pass
    return "invalid regular expression"


#: H303 — the Python regex engine's child process. It is a plain script run by the
#: backend's own interpreter (``-I -S``: no site, no user environment) so that a pattern
#: Python's backtracking ``re`` cannot finish — ``(a|aa)+$`` on a long line — is a
#: process the parent kills at the search deadline, never a thread it cannot stop. It
#: reads one JSON request on stdin (the pattern source, the files, the caps), decodes
#: each file as UTF-8 with replacement characters (so a latin-1 file is searched, as the
#: literal mode does), splits it on ``\n`` only (``\r`` stripped, the way editors count
#: lines), matches the WHOLE line (no window) and writes one JSON record per file,
#: flushed, so the rows of the files finished before a kill are kept. Its ``_snip`` is
#: :func:`_snippet`; tests pin that the two agree.
_PY_SCAN_WORKER = r'''
import json, os, re, sys
req = json.loads(sys.stdin.buffer.read())
rx = re.compile(req["source"], re.IGNORECASE if req["ignore_case"] else 0)
SNIP = req["snippet_chars"]
def _snip(line, index, width):
    if len(line) <= SNIP:
        return line
    index = max(0, min(index, len(line)))
    half = max(0, (SNIP - min(width, SNIP)) // 2)
    start = max(0, index - half)
    end = min(len(line), start + SNIP)
    start = max(0, end - SNIP)
    out = line[start:end]
    if start > 0:
        out = "…" + out
    if end < len(line):
        out = out + "…"
    return out
flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
for number, path in enumerate(req["files"]):
    rows, capped = [], False
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(req["max_bytes"])
    except OSError:
        data = b""
    lines = data.decode("utf-8", errors="replace").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for lineno, line in enumerate(lines, 1):
        if line.endswith("\r"):
            line = line[:-1]
        found = rx.search(line)
        if found is None:
            continue
        if len(rows) >= req["per_file"]:
            capped = True
            break
        rows.append([lineno, _snip(line, found.start(), max(1, found.end() - found.start()))])
    sys.stdout.write(json.dumps({"f": number, "rows": rows, "capped": capped}) + "\n")
    sys.stdout.flush()
'''


def _py_regex_scan(files: Sequence[Path], source: str, *, ignore_case: bool, deadline: float,
                   max_bytes: int, ceiling: float | None = None,
                   ) -> tuple[dict[Path, tuple[list[dict], bool]], bool] | None:
    """The Python regex engine over *files* (H303): ``({file: (rows, capped)}, timed_out)``
    for the files whose scan finished, or ``None`` when it cannot run (a frozen
    build has no Python to start; the caller then says ``regex_unavailable``).

    The scan runs in a child interpreter (:data:`_PY_SCAN_WORKER`) that is killed at
    *deadline*; ``timed_out`` is true then, and the dict holds only the files finished
    before the kill. No shell, stdin carries the request, and the child gets a scrubbed
    environment. The files are the walk's, opened without following a symlink."""
    if getattr(sys, "frozen", False) or not sys.executable:
        return None
    remaining = deadline - time.monotonic()
    if ceiling is not None:
        remaining = min(remaining, float(ceiling))
    if remaining <= 0:
        return {}, True
    request = json.dumps({
        "source": source, "ignore_case": ignore_case, "files": [str(file) for file in files],
        "max_bytes": max_bytes, "per_file": MAX_MATCHES_PER_FILE, "snippet_chars": SNIPPET_CHARS,
    }).encode("utf-8")
    env = {key: value for key, value in os.environ.items()
           if key in ("PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL")}
    timed_out = False
    try:
        proc = subprocess.run(  # nosec B603 - fixed argv, no shell, scrubbed env
            [sys.executable, "-I", "-S", "-c", _PY_SCAN_WORKER], input=request,
            capture_output=True, timeout=max(0.05, remaining), env=env, check=False,
        )
        stdout, code = proc.stdout or b"", proc.returncode
    except subprocess.TimeoutExpired as exc:
        stdout, code, timed_out = exc.stdout or b"", 0, True
    except (OSError, ValueError):
        return None
    result: dict[Path, tuple[list[dict], bool]] = {}
    for raw in stdout.splitlines():
        try:
            record = json.loads(raw)
            file = files[record["f"]]
            rows = [{"path": str(file), "line": int(n), "text": str(text)}
                    for n, text in record["rows"]]
        except (ValueError, KeyError, IndexError, TypeError):
            continue  # a record cut by the kill
        result[file] = (rows, bool(record.get("capped")))
    if code != 0 and not timed_out:
        return None
    return result, timed_out


def restore_snapshot(ref: object, *, tools: FileTools | None = None) -> bool:
    """Manifest rollback hook (``handler_ref='agents.core.file_tools:restore_snapshot'``)."""
    try:
        instance = tools if tools is not None else FileTools.from_env()
    except ValueError:
        return False
    return instance.restore_snapshot(ref)


# ── tool specs (shape-only preflights; the scope is bound at registration) ──

def _path_arg(args: Mapping[str, Any], *, required: bool) -> str | None:
    path = args.get("path")
    if path is None and not required:
        return None
    if not isinstance(path, str) or not path.strip() or len(path) > MAX_PATH_CHARS:
        raise ToolRPCValidationError("bad_path")
    if "\x00" in path:
        raise ToolRPCValidationError("bad_path")
    return path.strip()


def _preflight_read(args: dict) -> Mapping:
    clean: dict[str, Any] = {"path": _path_arg(args, required=True)}
    if "max_bytes" in args:
        value = args["max_bytes"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ToolRPCValidationError("bad_max_bytes")
        clean["max_bytes"] = value
    if "raw" in args:
        if not isinstance(args["raw"], bool):
            raise ToolRPCValidationError("bad_flag")
        clean["raw"] = args["raw"]
    if "offset" in args:
        value = args["offset"]
        if not _valid_offset(value):
            raise ToolRPCValidationError("bad_offset")
        clean["offset"] = value
    if "pages" in args:
        if document_reading.page_range(args["pages"]) is None or clean.get("raw"):
            raise ToolRPCValidationError("bad_pages", detail=_BAD_PAGES)
        clean["pages"] = args["pages"]
    for name in ("line_offset", "line_limit", "line_numbers", "max_line_chars"):
        if name in args:
            clean[name] = args[name]
    if "line_numbers" in clean or "max_line_chars" in clean:
        line_format = _line_format_args(clean)
        if isinstance(line_format, str):
            raise ToolRPCValidationError(line_format)
    if any(name in clean for name in ("line_offset", "line_limit", "line_numbers", "max_line_chars")):
        window = _line_window_args(clean)
        if isinstance(window, str):
            raise ToolRPCValidationError(window)
    return clean


def _preflight_list(args: dict) -> Mapping:
    clean: dict[str, Any] = {}
    path = _path_arg(args, required=False)
    if path is not None:
        clean["path"] = path
    if "max_entries" in args:
        value = args["max_entries"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ToolRPCValidationError("bad_max_entries")
        clean["max_entries"] = min(value, MAX_LIST_ENTRIES)
    return clean


def _preflight_search(args: dict) -> Mapping:
    """The search arguments, checked: a ``pattern`` (content search) or a ``glob``
    alone (file finding, H303) — neither is ``bad_pattern``; ``regex`` needs a
    pattern that compiles (``bad_regex``) and keeps star height one
    (``regex_too_complex``); a glob may hold ``/``, ``{a,b}`` alternation (at most
    :data:`MAX_GLOB_ALTERNATIVES` expansions) and a leading ``!`` negation, but no
    alternative may start with ``/`` (``bad_glob``)."""
    clean: dict[str, Any] = {}
    pattern = args.get("pattern")
    if pattern is not None:
        if (
            not isinstance(pattern, str) or not pattern or len(pattern) > MAX_PATTERN_CHARS
            or "\x00" in pattern
        ):
            raise ToolRPCValidationError("bad_pattern")
        clean["pattern"] = pattern
    path = _path_arg(args, required=False)
    if path is not None:
        clean["path"] = path
    for flag in ("case_sensitive", "whole_word", "regex", "include_ignored"):
        if flag in args:
            if not isinstance(args[flag], bool):
                raise ToolRPCValidationError("bad_flag")
            clean[flag] = args[flag]
    if "glob" in args:
        glob = args["glob"]
        if (
            not isinstance(glob, str) or not glob or len(glob) > MAX_GLOB_CHARS
            or "\x00" in glob or "\\" in glob or _compile_glob(glob) is None
        ):
            raise ToolRPCValidationError("bad_glob")
        clean["glob"] = glob
    if pattern is None and (clean.get("glob") is None or clean.get("regex")):
        raise ToolRPCValidationError("bad_pattern")
    if clean.get("regex"):
        try:
            _compile_regex(pattern, case_sensitive=bool(clean.get("case_sensitive")),
                           whole_word=bool(clean.get("whole_word")))
        except re.error:
            raise ToolRPCValidationError("bad_regex") from None
    if "max_matches" in args:
        value = args["max_matches"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ToolRPCValidationError("bad_max_matches")
        clean["max_matches"] = min(value, MAX_SEARCH_MATCHES)
    return clean


def _preflight_write(args: dict) -> Mapping:
    path = _path_arg(args, required=True)
    content = args.get("content")
    if not isinstance(content, str):
        raise ToolRPCValidationError("bad_content")
    return {"path": path, "content": content}


def _preflight_patch(args: dict) -> Mapping:
    path = _path_arg(args, required=True)
    clean: dict[str, Any] = {"path": path}
    v4a = args.get("patch")
    patches = args.get("patches")
    old_text = args.get("old_text")
    new_text = args.get("new_text")
    if isinstance(v4a, str) and v4a.strip():
        try:
            _parse_v4a_hunks(v4a)
            _check_patch_files(v4a, path, resolved=False)
        except ValueError as exc:
            raise ToolRPCValidationError(str(exc) or "bad_patch", detail=getattr(exc, "detail", "")) from None
        clean["patch"] = v4a
        return clean
    if isinstance(patches, list) and patches:
        if len(patches) > 64:
            raise ToolRPCValidationError("bad_patch")
        out_hunks: list[dict[str, Any]] = []
        for hunk in patches:
            if not isinstance(hunk, Mapping):
                raise ToolRPCValidationError("bad_patch")
            ot, nt = hunk.get("old_text"), hunk.get("new_text")
            if not isinstance(ot, str) or not ot or not isinstance(nt, str):
                raise ToolRPCValidationError("bad_patch")
            item: dict[str, Any] = {"old_text": ot, "new_text": nt}
            if "replace_all" in hunk:
                if not isinstance(hunk["replace_all"], bool):
                    raise ToolRPCValidationError("bad_patch")
                item["replace_all"] = hunk["replace_all"]
            out_hunks.append(item)
        clean["patches"] = out_hunks
        return clean
    if isinstance(old_text, str) and old_text and isinstance(new_text, str):
        clean["old_text"] = old_text
        clean["new_text"] = new_text
        if "replace_all" in args:
            if not isinstance(args["replace_all"], bool):
                raise ToolRPCValidationError("bad_patch")
            clean["replace_all"] = args["replace_all"]
        return clean
    raise ToolRPCValidationError("bad_patch")


def _preflight_delete(args: dict) -> Mapping:
    return {"path": _path_arg(args, required=True)}


_PATH_SCHEMA = {"type": "string", "maxLength": MAX_PATH_CHARS}

FILE_TOOL_SPECS: dict[str, dict[str, Any]] = {
    "file_read": {
        "description": (
            "Read one UTF-8 file inside the owner's file roots (bounded bytes), or the extracted text of "
            f"a document: {document_reading.READS}. Other document types (.doc, .xls, .ppt, Apple, macros) "
            "and archives are refused by name; raw=true returns any file's bytes. offset "
            "starts the read at that byte; a read that stops early returns next_offset — "
            "pass it back as offset to page through a large file or a spilled tool result. "
            "Or read by lines: line_offset (1-based first line) and line_limit (default "
            "500, at most 2000) return whole lines, and next_line_offset names the next "
            "page; a byte offset other than 0 and a line window cannot be combined. "
            "line_numbers=true prefixes each line with its number (cat -n style) — the mode "
            "for reading code — and max_line_chars (8..100000; default 2000 when numbered, "
            "no cap otherwise) cuts a longer line with a ' …[+N chars]' marker while it "
            "still counts as one line, so a minified line cannot fill a page by itself. "
            "pages='3-7' (or '3', '3-') reads only those pages of a PDF, slides, sheets, notebook cells or "
            "EPUB chapters; the result's pages says what its content covers. "
            "Documents may have at most 50 MB (50,000,000 bytes). Tables come as | rows; text boxes, "
            "headers, notes and comments of a .docx are included. What the text does not hold is reported "
            "beside it, and no OCR is done: coverage_warning (PDF pages without text or with garbled text, "
            "parts left out) and visual_content (pictures and charts; mostly_image_ranges are pages that "
            "are a picture with little text). Say so instead of concluding that a document is silent. "
            "A .png/.jpg/.gif/.webp image (up to 3,750,000 bytes) is returned as the image "
            "itself; raw=true returns its bytes."
        ),
        "gated": False,
        "trusted_execution": False,
        "capability_id": "tool:file_read",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": _PATH_SCHEMA,
                "max_bytes": {"type": "integer", "minimum": 1},
                "offset": {"type": "integer", "minimum": 0, "maximum": MAX_OFFSET},
                "line_offset": {"type": "integer", "minimum": 1, "maximum": MAX_OFFSET},
                "line_limit": {"type": "integer", "minimum": 1, "maximum": MAX_LINE_LIMIT},
                "line_numbers": {"type": "boolean"},
                "max_line_chars": {"type": "integer", "minimum": MIN_LINE_CHARS,
                                   "maximum": MAX_LINE_CHARS},
                "pages": {"type": "string", "maxLength": 17},
                "raw": {"type": "boolean"},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        "preflight": _preflight_read,
    },
    "file_list": {
        "description": (
            "List one directory inside the owner's file roots (bounded entries, not "
            "recursive). To find files by name across subdirectories use file_search "
            "with glob and no pattern."
        ),
        "gated": False,
        "trusted_execution": False,
        "capability_id": "tool:file_list",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": _PATH_SCHEMA,
                "max_entries": {"type": "integer", "minimum": 1, "maximum": MAX_LIST_ENTRIES},
            },
            "additionalProperties": False,
        },
        "preflight": _preflight_list,
    },
    "file_search": {
        "description": (
            "Search file contents inside the owner's file roots — the replacement for "
            "grep/rg/find in a terminal. pattern is a literal phrase (case-insensitive "
            "unless case_sensitive; whole_word available) or, with regex=true, a regular "
            "expression in PYTHON re syntax (\\\\w \\\\d \\\\s \\\\b are Unicode; no POSIX classes), "
            "matched against whole lines in a child process that is killed at the "
            "deadline: an invalid regex or one meaning something else elsewhere — a POSIX "
            "class like [[:alpha:]], \\\\< or \\\\>, a nested set — is refused as bad_regex, a "
            "nested unbounded repeat like (a+)+ as regex_too_complex, and a pattern that "
            "cannot finish in time stops with stopped_by 'deadline' and the rows found so "
            "far. Returns bounded snippets with path and line; "
            "says when a cap stopped the search. glob narrows the files; glob WITHOUT "
            "pattern finds files recursively (mode 'glob': files with their size, bounded "
            "by max_matches) — use it instead of walking directories with file_list. "
            "Glob syntax: * ? [abc] [!abc]; {py,md} alternation ('*.{py,md}', at most 32 "
            "expansions); a leading ! negates ('!*.min.js' = files that do not match); a "
            "glob without / matches the file name ('*.py'), one with / matches the path "
            "relative to path ('src/**/*.ts', '**/' also matches depth zero); case "
            "matters; no absolute paths. node_modules, venv/.venv, __pycache__, dist, "
            "build, target, .tox, caches and plain directory names in the root's "
            ".gitignore are not entered (reported as ignored) unless include_ignored=true; "
            "a path inside one is searched. Secret-looking files are never searched."
        ),
        "gated": False,
        "trusted_execution": False,
        "capability_id": "tool:file_search",
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "minLength": 1, "maxLength": MAX_PATTERN_CHARS},
                "regex": {"type": "boolean"},
                "include_ignored": {"type": "boolean"},
                "path": _PATH_SCHEMA,
                "glob": {"type": "string", "minLength": 1, "maxLength": MAX_GLOB_CHARS},
                "case_sensitive": {"type": "boolean"},
                "whole_word": {"type": "boolean"},
                "max_matches": {"type": "integer", "minimum": 1, "maximum": MAX_SEARCH_MATCHES},
            },
            "additionalProperties": False,
        },
        "preflight": _preflight_search,
    },
    "file_write": {
        "description": (
            "Propose replacing one file's contents inside the owner's file roots; "
            "runs only after approval, with the previous bytes snapshotted for restore. "
            "A file that steers a future run (SOUL.md, AGENTS.md, CLAUDE.md, ...) is "
            "asked as its own class and the owner is told so."
        ),
        "gated": True,
        "trusted_execution": True,
        "capability_id": "tool:file_write",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": _PATH_SCHEMA,
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
        "preflight": _preflight_write,
    },
    "file_patch": {
        "description": (
            "Propose a targeted edit to one UTF-8 file inside the owner's file roots "
            "(old_text/new_text, a patches list of hunks, or V4A '*** Begin Patch' text); "
            "runs only after approval with preimage snapshot restore, unified diff output, and "
            "post-edit Python/JSON syntax checks. The old text is found when only its spaces, "
            "indentation or typographic characters differ from the file; text that stands in "
            "more than one place, or is only similar, is refused. Instruction files (SOUL.md, AGENTS.md, ...) are "
            "classed like file_write."
        ),
        "gated": True,
        "trusted_execution": True,
        "capability_id": "tool:file_patch",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": _PATH_SCHEMA,
                "old_text": {"type": "string", "minLength": 1},
                "new_text": {"type": "string"},
                "replace_all": {"type": "boolean"},
                "patch": {"type": "string", "minLength": 1,
                          "description": "V4A text for the file in path alone, from *** Begin Patch to *** End Patch; "
                                         "another file, an added, deleted or moved one is refused. "
                                         "'@@ def name' looks below that line."},
                "patches": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 64,
                    "items": {
                        "type": "object",
                        "properties": {
                            "old_text": {"type": "string", "minLength": 1},
                            "new_text": {"type": "string"},
                            "replace_all": {"type": "boolean"},
                        },
                        "required": ["old_text", "new_text"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        "preflight": _preflight_patch,
    },
    "file_delete": {
        "description": (
            "Propose deleting one file inside the owner's file roots; runs only after "
            "approval, with the bytes snapshotted for restore. Deleting a file that "
            "steers a future run is asked as its own class."
        ),
        "gated": True,
        "trusted_execution": True,
        "capability_id": "tool:file_delete",
        "input_schema": {
            "type": "object",
            "properties": {"path": _PATH_SCHEMA},
            "required": ["path"],
            "additionalProperties": False,
        },
        "preflight": _preflight_delete,
    },
}

GATED_TOOL_KINDS = tuple(
    f"toolrpc.{name}" for name, spec in FILE_TOOL_SPECS.items() if spec["gated"]
)


def file_tools_enabled() -> bool:
    return env_flag(FLAG)


#: H296 — the models trained on OpenAI's ``apply_patch`` text (V4A) are told of it; to any other
#: it is one more form to get wrong. Every form is accepted from every model.
_V4A_MODEL = re.compile(r"(?:^|[/:_-])(?:chatgpt|gpt|codex|o[1-9])(?=[-_.:\d]|$)", re.IGNORECASE)


def speaks_v4a(model: str | None) -> bool:
    return not model or _V4A_MODEL.search(model) is not None


def _live_schema(name: str, tools: Callable[[], FileTools]) -> Callable[[], dict | None] | None:
    """H296 — what *name* takes here now: the size limit the owner set, the documents this
    hub has a parser for, and the patch form the model asking was trained on."""
    declared = FILE_TOOL_SPECS[name]["description"]

    def read() -> dict:
        cap = tools().max_bytes
        out: dict[str, Any] = {"properties": {"max_bytes": {
            "maximum": cap, "description": f"The most bytes one read returns; at most {cap:,} here, also the default."}}}
        missing = [suffix for suffix in (".pdf", ".docx") if not _parser_available(suffix)]
        if missing:
            out["description"] = (f"This hub has no parser for {' or '.join(missing)}: read such a file with raw=true "
                                  f"for its bytes, or tell the owner. {declared}")
        return out

    def write() -> dict:
        cap = tools().max_bytes
        return {"properties": {"content": {"maxLength": cap, "description": f"At most {cap:,} bytes here."}}}

    def patch() -> dict | None:
        from .tool_rpc import offered_model

        if speaks_v4a(offered_model()):
            return None
        told = declared.replace("(old_text/new_text, a patches list of hunks, or V4A '*** Begin Patch' text)",
                                "(old_text/new_text, or a patches list of hunks)")
        return {"description": told, "omit": ["patch"]}

    return {"file_read": read, "file_write": write, "file_patch": patch}.get(name)


def register_file_tools(
    server: Any,
    tools: FileTools | None = None,
    *,
    enabled: bool | None = None,
    mutation_intake: Callable[[str, str, dict, Mapping[str, Any] | None], int] | None = None,
    mutation_review: Callable[[str, int], Awaitable[dict | None]] | None = None,
) -> list[str]:
    """Register the five file tools on a ToolRPC server. Default-off: returns
    ``[]`` without touching the server unless ``JARVIS_FILE_TOOLS`` is on (or
    ``enabled=True`` is passed explicitly)."""
    on = file_tools_enabled() if enabled is None else bool(enabled)
    if not on:
        return []
    if mutation_intake is not None and not callable(mutation_intake):
        raise ValueError("mutation_intake must be callable")
    instance = tools if tools is not None else FileTools.from_env()

    def _current_instance():
        from .kanban.workspace_context import file_tools_for_workspace

        return file_tools_for_workspace(instance)

    def _preflight(name):
        def validate(args):
            try:
                current = _current_instance()
            except FileScopeError as exc:
                raise ToolRPCValidationError(exc.reason) from None
            return current.preflight(name)(args)
        return validate

    from .tool_recovery import reviewed_read

    def _noted(tools, args: Mapping[str, Any]) -> None:
        """H066 — say which file this turn reads, links followed now, before it is read. One
        that does not resolve in the scope (a spilled result, no root) is one nobody knows."""
        from .llm.auxiliary_routes import note_file

        try:
            path = args.get("path")
            note_file(str(tools.scope.resolve(path) if path is not None else tools.scope.roots[0]))
        except (FileScopeError, IndexError, TypeError):
            note_file("")

    @reviewed_read
    async def _read(args: dict) -> dict:
        _noted(_current_instance(), args)
        return await _current_instance().read_file(args)

    @reviewed_read
    async def _list(args: dict) -> dict:
        _noted(_current_instance(), args)
        return await _current_instance().list_dir(args)

    @reviewed_read
    async def _search(args: dict) -> dict:
        _noted(_current_instance(), args)
        return await _current_instance().search_files(args)

    async def _in_recorded_tree(args: dict, run):
        # G11 review B1: the card carries the tree its turn was bound to (preflight
        # already held the absolute path to it); the write runs confined to that tree.
        call = dict(args)
        tree = call.pop("tree", None)
        if tree is None:
            return await run(_current_instance(), call)
        from . import worktrees

        if worktrees.bound_tree() is not None:
            return await run(_current_instance(), call)
        with worktrees.tree_scope(tree):
            return await run(_current_instance(), call)

    async def _write(args: dict) -> dict:
        # Reached only through ToolRPCServer.execute after durable approval
        # (gated tools never run inline from handle()), and only after that
        # execute matched the call's H506 class against the approved card.
        async def run(tools, call):
            _noted(tools, call)
            return await tools.write_file(call, approved=True)

        return await _in_recorded_tree(args, run)

    async def _patch(args: dict) -> dict:
        async def run(tools, call):
            _noted(tools, call)
            return await tools.patch_file(call, approved=True)

        return await _in_recorded_tree(args, run)

    async def _delete(args: dict) -> dict:
        return await _in_recorded_tree(args, lambda tools, call: tools.delete_file(call, approved=True))

    def _classify(args: dict) -> Mapping[str, Any] | None:
        # H506 — server-owned, registered here, never selectable by call data: a
        # sandboxed script cannot label its own write, nor strip the label off one.
        return _current_instance().classify_mutation(args)

    def _gated_intake(name: str):
        def intake(actor: str, args: dict) -> int:
            # The registrar owns this callback. Recheck the worker binding at the
            # last synchronous boundary before the coordinator queues its action.
            try:
                current = _current_instance()
                labels = current.classify_mutation(args)
                latest = _current_instance()
                if getattr(current, "binding", None) is not getattr(latest, "binding", None):
                    raise FileScopeError("outside_scope")
            except FileScopeError as exc:
                raise ToolRPCValidationError(exc.reason) from None
            return mutation_intake(actor, name, args, labels)

        return intake

    def _gated_review(name: str):
        async def review(actor: str, args: dict, task_id: int) -> dict | None:
            # H066: an edit the owner's timed permission covers has its result in this turn.
            return await mutation_review(name, task_id)

        return review

    reviewed = ("file_write", "file_patch") if mutation_intake and mutation_review else ()

    def _place(name):
        return lambda args, answer: _current_instance().place(name, args, answer)

    handlers = {
        "file_read": _read, "file_list": _list, "file_search": _search,
        "file_write": _write, "file_patch": _patch, "file_delete": _delete,
    }
    classifiers: dict[str, Callable[[dict], Mapping[str, Any] | None]] = {
        "file_write": _classify, "file_patch": _classify, "file_delete": _classify,
    }
    registered: list[str] = []
    for name, spec in FILE_TOOL_SPECS.items():
        server.register_tool(
            name,
            handlers[name],
            gated=spec["gated"],
            description=spec["description"],
            input_schema=spec["input_schema"],
            capability_id=spec["capability_id"],
            preflight=_preflight(name),
            trusted_execution=spec["trusted_execution"],
            classifier=classifiers.get(name),
            gated_intake=_gated_intake(name) if mutation_intake is not None and spec["gated"] else None,
            gated_review=_gated_review(name) if name in reviewed else None,
            schema_overrides=_live_schema(name, _current_instance),
            # H399 — a mutation runs alone: a read of the same path in the same step
            # must see it either wholly before or wholly after, never mid-write.
            parallel_safe=False if spec["gated"] else None,
            # H325 — the ungated three only read; the gated two keep the gated contract
            # (they snapshot first, and the kernel's `file.write` rollback is `restore`).
            risk=None if spec["gated"] else "read_only",
            place=_place(name),
        )
        registered.append(name)
    return registered


__all__ = [
    "KIND", "FLAG", "ROOTS_ENV", "MAX_BYTES_ENV", "DEFAULT_MAX_BYTES", "MAX_OFFSET", "IMAGE_SUFFIXES",
    "FILE_WRITE_CONTRACT", "FILE_TOOL_SPECS", "GATED_TOOL_KINDS",
    "FileScope", "FileScopeError", "FileTools", "Snapshot", "SnapshotStore",
    "SECRET_NAME_TOKENS", "looks_secret_name", "restore_snapshot", "register_file_tools",
    "INSTRUCTION_BASE_NAMES", "INSTRUCTION_FILE_NAMES", "INSTRUCTION_FILE_SUFFIXES",
    "INSTRUCTION_CLASS", "INSTRUCTION_NOTICE",
    "looks_instruction_name", "instruction_labels",
    "file_tools_enabled",
]
