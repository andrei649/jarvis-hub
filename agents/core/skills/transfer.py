"""H345 - a skill as a content-addressed package, and the inbox its receiver decides from.

One hub offers a skill it was told to share; another hub receives it over the encrypted
device sync or an organisation's mirror (:mod:`agents.core.e2e_sync`). This module knows
nothing about either: it packs a folder, checks what arrived, keeps it, and installs it
when the receiving owner says so. A skill made from a document (H619,
:mod:`.document_skill`) is kept, read and approved here in the same way.

* **Content-addressed.** A package's address is the fingerprint of its paths and bytes, the
  one the loader computes for an installed folder (:func:`signing.source_snapshot`). Every
  file travels under its own sha256, so a file two skills share travels once. The receiver
  recomputes both; a package that is not what its address says is dropped.
* **An offer, never a copy.** What arrives is stored outside every skills tree. The owner
  reads all of it and approves one exact address; anything else (another address, a folder
  that changed since) is refused. A skill that is refused stays refused when it is sent
  again.
* **An approval is an install.** It crosses ``skill.install``, lands quarantined, and is then
  promoted by the loader's own ``approve_generated_skill`` (``skill.generation``, bound to
  the same fingerprint). No signature travels: the sender's says nothing about this hub.
  The package is scored first (:mod:`.package_scan`); a dangerous one is never placed.
* **The replaced folder is kept** next to the ones a pinned update keeps, and the change is
  in the skill ledger (:mod:`.mutation_ledger`), where it can be undone.
* **An approval can be taken back** (:func:`withdraw`): the skill waits for review again, for
  every conversation. The hubs it was sent to do the same when they hear of it.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agents.core import archive_safe
from agents.core.security.store_seal import SealedConnection

from . import mutation_ledger, package_scan, signing
from .validate import SkillDocumentInvalid, declared_name, require_valid

logger = logging.getLogger("jarvis.skills.transfer")

FORMAT = 1
PACKAGE = "skill_package"
BLOB = "skill_blob"
WITHDRAWN = "skill_withdrawn"
#: The two ways a skill arrives: the owner's own devices, or an organisation's mirror.
TIERS = ("devices", "org")
#: An offer this hub made to its own owner, out of a document.
DOCUMENT_TIER = "document"

MAX_FILES = 200
MAX_PACKAGE_BYTES = 1024 * 1024
MAX_OFFERS = 256
MAX_INBOX_BYTES = 32 * 1024 * 1024

FOLDER = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_ADDRESS = re.compile(r"sha256:[0-9a-f]{64}\Z")
_WINDOWS_NAMES = re.compile(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?\Z")
_ENV_FILE = re.compile(r"(?i)\.env(\..+)?\Z")
_KEY_FILE = re.compile(r"(?i)(.+\.(pem|key|p12|pfx|keystore)|id_(rsa|dsa|ecdsa|ed25519)|\.netrc|\.npmrc|\.pypirc)\Z")
#: What an import record may tell the receiver about where the sender got the skill.
_PROVENANCE = ("source_repository", "source_commit", "source_release_tag", "source_path", "content_sha256",
               "source_origin", "source_snapshot", "source_version")
#: Files the hub writes about a skill, never part of one.
_RESERVED = frozenset(name.casefold() for name in (*signing._CONTROL_METADATA, "ACQUIRED_SANDBOX_ONLY"))

#: Left behind by a file manager, Python or git; never part of a skill.
_LEFTOVERS = frozenset({"__pycache__", ".git", ".ds_store", "thumbs.db"})
#: A folder larger than this on disk, leftovers included, is not read at all.
_MAX_FOLDER_BYTES = 64 * 1024 * 1024

_STAGE_PREFIX = ".nerva-share-"
_APPLICATION_ID = 0x4E53534B
_INSTALL_LOCK = threading.RLock()


class TransferRefused(ValueError):
    """A refusal: a code a client can act on, and the reason in plain words."""

    def __init__(self, code: str, detail: str, *, status: int = 409):
        self.code, self.detail, self.status = code, detail, status
        super().__init__(detail)


# -- the package -----------------------------------------------------------------------

def label(value: object, limit: int = 64) -> str:
    """One visible line of a sender's text: a name, an author, a licence."""
    from ..security.quarantine import strip_invisible

    raw = strip_invisible(str(value)) if isinstance(value, str) else ""
    shown = "".join(" " if ch.isspace() else ch for ch in raw if ch.isspace() or not unicodedata.category(ch).startswith("C"))
    return " ".join(shown.replace("[", "(").replace("]", ")").split())[:limit]


def address_of(files: dict[str, bytes]) -> str:
    """The fingerprint :func:`signing.source_snapshot` gives a folder holding ``files``."""
    digest = hashlib.sha256()
    for name in sorted(files):
        content = files[name]
        digest.update(name.encode("utf-8") + b"\0file\0" + len(content).to_bytes(8, "big") + content)
    return f"sha256:{digest.hexdigest()}"


def _import_record(content: bytes | None) -> dict | None:
    """``manifest.json`` when it is the record an import wrote, not a file of the skill."""
    try:
        data = json.loads(content.decode("utf-8")) if content is not None else None
    except (UnicodeError, ValueError, RecursionError):
        return None
    if isinstance(data, dict) and (data.get("imported") is True or "install_id" in data or "source_install" in data):
        return data
    return None


def _content(files: dict[str, bytes]) -> tuple[dict[str, bytes], dict | None]:
    """The files of a skill that make up its package, and the import record left out of it.
    The record names folders of this computer, so only its public source travels."""
    kept = {name: content for name, content in files.items()
            if not _LEFTOVERS & {part.casefold() for part in name.split("/")}}
    record = _import_record(kept.get("manifest.json"))
    if record is not None:
        del kept["manifest.json"]
    return kept, record


def _check_paths(names) -> None:
    """Every path is one a folder can hold on any of the owner's systems, once."""
    seen: set[str] = set()
    parents: set[str] = set()
    for name in names:
        try:
            parts = archive_safe.normalize_member(name)
        except (archive_safe.ArchiveRejected, TypeError) as exc:
            raise TransferRefused("unsafe_path", "a file has an unsafe path", status=422) from exc
        odd = any(part != part.rstrip(". ") or _WINDOWS_NAMES.match(part) or len(part.encode("utf-8")) > 200
                  or any(ch in '<>:"|?*' or unicodedata.category(ch).startswith("C") for ch in part)
                  for part in parts)
        if "/".join(parts) != name or len(name) > 400 or odd or unicodedata.normalize("NFC", name) != name:
            raise TransferRefused("unsafe_path", "a file has an unsafe path", status=422)
        if len(parts) == 1 and name.casefold() in _RESERVED:
            raise TransferRefused("control_file", f"it carries {name}, which only this hub may write", status=422)
        folded = name.casefold()
        above = {"/".join(parts[:i]).casefold() for i in range(1, len(parts))}
        if folded in seen or folded in parents or above & seen:
            raise TransferRefused("unsafe_path", "two of its files would land on one path", status=422)
        seen.add(folded)
        parents |= above


@dataclass(frozen=True)
class Package:
    folder: str
    files: dict[str, bytes]
    address: str
    author: str = ""
    provenance: dict[str, str] = field(default_factory=dict)


#: Text that names where a key is read from, or stands for one: not a key.
_NOT_A_KEY = re.compile(
    r"""(?:os\.environ(?:\.get)?|os\.getenv|process\.env)\s*[\[(]\s*['"][A-Z0-9_]+['"]\s*(?:,\s*(?:""|''|None)\s*)?[\])]"""
    r"""|process\.env\.[A-Z0-9_]+|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|<[A-Za-z][A-Za-z _-]*>|\byour[-_][a-z_-]+|\bsk-\.\.\.""")


#: The login of an address: ``name:password@``, or a token alone. It ends at the first ``/``, as the
#: address does (``host:8080/@me`` has none), and an image's digest is not a host. The lengths are
#: bounded, so a long text takes linear time.
_IN_ADDRESS = re.compile(
    r""":\\?/\\?/([^\s/:@?#"'<>`]{0,256})(?::([^\s/?#"'<>`\[\]]{1,256}))?@(?!sha\d+:)""")
#: ``curl -u name:password``, or ``-su``. ``docker run -u`` takes a user and a group there, ``date -u``
#: a format. ASCII only: two letters and a colon are in every picture.
_IN_OPTION = re.compile(
    r"""(?a)(?<![\w-])(?:-[A-Za-z]{0,8}u|--(?:proxy-)?user)[ =]?["']?(?![:"'/]|\+["']?%)[!-.0-9;-~]{1,64}:([!#-&(-.0-~]{8,256})""")
#: What an example writes for the password: the word itself, a blank, a variable, or a template's field.
_STANDS_FOR_A_PASSWORD = re.compile(
    r"(?i)(?:[a-z]+[-_])*(?:my|your|the|user|db|api|auth|access)?"
    r"(?:pass|passwd|password|pwd|pw|passphrase|secret|token|key|changeme|value|x+|[a-z])"
    r"|[\W_]+|\$\d|%[a-z]|%\w+%|[$#%]?[{(].*[)}]s?")
#: A list that goes on behind a port: ``http://localhost:3000,me@example.com``. Only for this computer
#: itself, which is no user name; behind any other word it can be a password.
_THIS_COMPUTER = re.compile(r"(?i)localhost|127(?:\.\d{1,3}){3}")
_PORT_AND_MORE = re.compile(r"\d{1,5}[,;].*")
#: Programs whose ``-u`` is something else: "only newer files", or a user and a group. Between the two
#: stand options only, on one line or several. One that takes its value as the next word is on the list,
#: because any other word is the image, and a ``-u`` behind the image is read by the program in it.
_SPACE = r"(?:\s|\\\r?\n)+"
_WORD = r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s"'])+"""
_VALUE = rf"(?:[^\S\r\n]|\\\r?\n)+(?!-){_WORD}"
_RUN_OPTIONS = (r"(?:-[A-Za-z]{0,6}[vepwhm]|--(?:name|volume|env|env-file|publish|workdir|hostname|memory|cpus|gpus"
                r"|network|net|mount|entrypoint|platform|label|restart|add-host|device|cap-add|cap-drop"
                r"|security-opt|shm-size|tmpfs))")
_COMPOSE_OPTIONS = r"(?:-[fp]|--(?:file|project-name|project-directory|profile|env-file))"
_OTHER_OPTION = re.compile(
    rf"(?:\brsync(?:{_SPACE}-{_WORD}){{0,16}}"
    rf"|\b(?:docker|podman)(?:(?:{_SPACE}container)?{_SPACE}(?:run|exec|create)"
    rf"|(?:{_SPACE}|-)compose(?:{_SPACE}(?:{_COMPOSE_OPTIONS}{_VALUE}|-{_WORD})){{0,8}}{_SPACE}(?:run|exec))"
    rf"(?:{_SPACE}(?:{_RUN_OPTIONS}{_VALUE}|-{_WORD})){{0,16}}){_SPACE}$")
#: Digits in two places, which a person's name with a year or a number behind it does not have.
_A_TOKEN = re.compile(r"\d[^\d]*[A-Za-z][^\d]*\d")


def _holds_login(text: str) -> bool:
    """A password or a token written into an address, or into the option that takes both."""
    for user, word in _IN_ADDRESS.findall(text):
        if _THIS_COMPUTER.fullmatch(user) and _PORT_AND_MORE.fullmatch(word):
            continue
        if word and not _STANDS_FOR_A_PASSWORD.fullmatch(word):
            return True
        if not word and len(user) >= 16 and _A_TOKEN.search(re.sub(r"%[0-9A-Fa-f]{2}", "", user)):
            return True                         # https://<token>@host
    return any(_letters_and_digits(found[1]) and not _STANDS_FOR_A_PASSWORD.fullmatch(found[1])
               and not _OTHER_OPTION.search(text[max(0, found.start() - 600):found.start()])
               for found in _IN_OPTION.finditer(text))


def _letters_and_digits(word: str) -> bool:
    return bool(re.search(r"[0-9]", word) and re.search(r"[A-Za-z]", word))


def _holds_key(text: str) -> bool:
    """A key of a known shape, a value this hub holds, the login of an address, or a long random
    value a word calls a key."""
    from ..security.log_redaction import scrub_credentials
    from ..security.scanner import states_a_secret

    return _holds_login(text) or scrub_credentials(text) != text or states_a_secret(text)


def _credential_at(name: str, content: bytes) -> str:
    """Where ``content`` holds something that looks like a key (``file line n``), or ""."""
    leaf, shown = name.rsplit("/", 1)[-1], label(name, 200)
    if (_ENV_FILE.match(leaf) and not leaf.lower().endswith((".example", ".sample"))) or _KEY_FILE.match(leaf):
        return shown
    # Whatever the encoding, a key is plain ASCII: UTF-16 puts a zero byte beside each letter.
    text = _NOT_A_KEY.sub("", content.replace(b"\0", b"").decode("utf-8", "replace"))
    if not _holds_key(text):
        return ""
    line = next((n for n, row in enumerate(text.split("\n"), 1) if _holds_key(row)), 0)
    return f"{shown} line {line}" if line else shown


def pack(folder: Path) -> Package:
    """The skill in ``folder`` as it may leave this hub, or :class:`TransferRefused`."""
    folder = Path(folder)
    slug = folder.name.lower()
    if not FOLDER.match(slug):
        raise TransferRefused("folder_name", "its folder name cannot be shared", status=422)
    if (folder / "PENDING_REVIEW").exists():
        raise TransferRefused("awaiting_review", "it still waits for your review on this hub")
    if (folder / "ACQUIRED_SANDBOX_ONLY").exists():
        raise TransferRefused("sandbox_only", "it runs only in this hub's sandbox and is not shared")
    large = f"it is larger than {MAX_PACKAGE_BYTES // 1024} KB or {MAX_FILES} files"
    try:
        on_disk = 0
        for path in folder.rglob("*"):          # bounded before any byte is read into memory
            info = path.lstat()
            on_disk += info.st_size if stat.S_ISREG(info.st_mode) else 0
            if on_disk > _MAX_FOLDER_BYTES:
                raise TransferRefused("too_large", large)
        files, record = _content({item.relative_path: item.content for item in signing.source_snapshot(folder).files})
    except OSError as exc:
        raise TransferRefused("unreadable", "its folder holds a link or a file that could not be read") from exc
    if len(files) > MAX_FILES or sum(map(len, files.values())) > MAX_PACKAGE_BYTES:
        raise TransferRefused("too_large", large)
    provenance: dict[str, str] = {}
    if record is not None:
        provenance = {key: label(record[key], 200) for key in (*_PROVENANCE, "license")
                      if isinstance(record.get(key), str) and label(record[key], 200)}
    try:
        require_valid(files.get("SKILL.md", b""))
    except SkillDocumentInvalid as exc:
        raise TransferRefused("invalid_skill_md", "its SKILL.md is not valid", status=422) from exc
    _check_paths(files)
    held = next(filter(None, (_credential_at(name, files[name]) for name in sorted(files))), "")
    if any(map(_holds_key, provenance.values())):
        held = "the recorded source"
    if any(map(_holds_key, files)):
        held = "a file name"                    # first: any other answer would repeat that name
    if held:
        raise TransferRefused("holds_credential", f"{held} holds something that looks like a key or password; take it "
                                                  "out, or write a placeholder such as <your key>, to share the skill")
    return Package(slug, files, address_of(files), shared_by(folder).get("author", ""), provenance)


def records(package: Package, *, author: str = "", sent: set[str] | None = None) -> list[dict]:
    """What travels for ``package``: its list of files, then each file not in ``sent`` yet."""
    sent = set() if sent is None else sent
    listing, blobs = [], []
    for name in sorted(package.files):
        content = package.files[name]
        digest = hashlib.sha256(content).hexdigest()
        listing.append({"path": name, "sha256": digest, "size": len(content)})
        if digest not in sent:
            sent.add(digest)
            blobs.append({"artefact_type": BLOB, "sha256": digest, "data": base64.b64encode(content).decode("ascii")})
    head = {"artefact_type": PACKAGE, "format": FORMAT, "folder": package.folder, "address": package.address,
            "files": listing, "author": package.author or author, "provenance": package.provenance}
    return [head, *blobs]


def blobs_of(received: list[dict]) -> dict[str, bytes]:
    """The files that arrived, each under the digest its own bytes have."""
    out: dict[str, bytes] = {}
    for row in received:
        if isinstance(row, dict) and row.get("artefact_type") == BLOB and isinstance(row.get("data"), str):
            with contextlib.suppress(ValueError):
                content = base64.b64decode(row["data"], validate=True)
                if len(content) <= MAX_PACKAGE_BYTES:
                    out[hashlib.sha256(content).hexdigest()] = content
    return out


def unpack(row: dict, blobs: dict[str, bytes]) -> Package:
    """The package ``row`` describes, rebuilt and checked against its own address."""
    folder, listing, address = row.get("folder"), row.get("files"), row.get("address")
    if row.get("format") != FORMAT:
        raise TransferRefused("unknown_format", "it was sent by a hub of another version", status=422)
    if (not isinstance(folder, str) or not FOLDER.match(folder) or _WINDOWS_NAMES.match(folder)
            or folder != folder.rstrip(".") or not isinstance(address, str) or not _ADDRESS.match(address)
            or not isinstance(listing, list) or not 1 <= len(listing) <= MAX_FILES):
        raise TransferRefused("malformed", "its description is not valid", status=422)
    files: dict[str, bytes] = {}
    total = 0
    for item in listing:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise TransferRefused("malformed", "its description is not valid", status=422)
        digest = item.get("sha256")
        if not isinstance(digest, str) or not _SHA.match(digest) or digest not in blobs:
            raise TransferRefused("incomplete", "a file of it did not arrive", status=422)
        if item["path"] in files:
            raise TransferRefused("unsafe_path", "two of its files would land on one path", status=422)
        files[item["path"]] = blobs[digest]
        total += len(blobs[digest])
        if total > MAX_PACKAGE_BYTES:
            raise TransferRefused("too_large", "it is larger than a shared skill may be", status=422)
    _check_paths(files)
    if address_of(files) != address:
        raise TransferRefused("address_mismatch", "its files are not the ones its address names", status=422)
    if _import_record(files.get("manifest.json")) is not None:
        raise TransferRefused("control_file", "it carries an import record, which only this hub may write", status=422)
    try:
        require_valid(files.get("SKILL.md", b""))
    except SkillDocumentInvalid as exc:
        raise TransferRefused("invalid_skill_md", "its SKILL.md is not valid", status=422) from exc
    source = row.get("provenance")
    provenance = {key: label(source[key], 200) for key in (*_PROVENANCE, "license")
                  if isinstance(source, dict) and isinstance(source.get(key), str) and label(source[key], 200)}
    return Package(folder, files, address, label(row.get("author")), provenance)


# -- what an installed shared skill says about itself ------------------------------------

def shared_by(folder: Path) -> dict[str, str]:
    """``{"tier", "author", "device", "address"}`` of a skill installed from an offer, else ``{}``."""
    from .loader import EXTERNAL_SOURCE_MARKER, _small_file

    raw = _small_file(Path(folder) / EXTERNAL_SOURCE_MARKER)
    if raw is None:
        return {}
    fields = dict(line.partition("=")[::2] for line in raw.decode("utf-8", "replace").splitlines())
    if fields.get("source") != "shared" or fields.get("tier") not in TIERS:
        return {}
    return {"tier": fields["tier"], "author": label(fields.get("author", "")),
            "device": label(fields.get("device", "")), "address": fields.get("address", "")}


def org_label(folder: Path) -> str:
    """``[org-shared: by <author>]`` for a skill that came from an organisation, else ``""``."""
    shared = shared_by(folder)
    return f"[org-shared: by {shared['author'] or 'unknown'}]" if shared.get("tier") == "org" else ""


# -- the inbox ---------------------------------------------------------------------------

_COLUMNS = ("id", "tier", "folder", "address", "source", "source_label", "author", "provenance", "state",
            "received_at", "decided_at", "kept_copy", "files")


class SkillInbox:
    """Offers that wait for the owner, and what was decided about earlier ones."""

    def __init__(self, path: Path):
        self.path = Path(path)

    @contextlib.contextmanager
    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
        if not stat.S_ISREG(self.path.lstat().st_mode):
            raise sqlite3.OperationalError("the inbox is not a plain file")
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None, factory=SealedConnection)      # H495
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE")
            found = conn.execute("PRAGMA application_id").fetchone()[0]
            if found not in (0, _APPLICATION_ID):
                raise sqlite3.OperationalError("the inbox file belongs to something else")
            if found == 0:
                conn.execute(f"PRAGMA application_id={_APPLICATION_ID}")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS offers (id TEXT PRIMARY KEY, tier TEXT NOT NULL, folder TEXT NOT NULL,"
                " address TEXT NOT NULL, source TEXT NOT NULL, source_label TEXT NOT NULL, author TEXT NOT NULL,"
                " provenance TEXT NOT NULL, state TEXT NOT NULL, received_at REAL NOT NULL, decided_at REAL,"
                " kept_copy TEXT NOT NULL DEFAULT '', files TEXT)")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def pending_count(self) -> int:
        if not self.path.exists():
            return 0
        try:
            with self._open() as conn:
                return conn.execute("SELECT count(*) FROM offers WHERE state='pending'").fetchone()[0]
        except (OSError, sqlite3.Error):
            return 0

    def rows(self) -> list[dict]:
        if not self.path.exists():
            return []
        with self._open() as conn:
            found = conn.execute(f"SELECT {', '.join(_COLUMNS[:-1])} FROM offers "  # nosec B608 - fixed names
                                 "ORDER BY state='pending' DESC, received_at DESC").fetchall()
        return [dict(row) for row in found]

    def get(self, offer_id: str) -> dict:
        row = None
        if self.path.exists():
            with self._open() as conn:
                row = conn.execute("SELECT * FROM offers WHERE id=?", (str(offer_id),)).fetchone()
        if row is None:
            raise TransferRefused("no_such_offer", "there is no such offer on this hub", status=404)
        return dict(row)

    def receive(self, package: Package, *, tier: str, source: str, source_label: str, installed: str | None,
                came_as: str = "", asked: bool = False) -> str:
        """Keep ``package`` as an offer. ``installed`` is the address of the skill that folder
        holds here now, or None; ``came_as`` the address it was received under, if it was. Returns
        ``already_here``, ``already_rejected``, ``removed_here``, ``changed_here``,
        ``already_offered`` or ``offered``. ``asked``: the owner wants this very offer now, whatever
        was decided about the same bytes before."""
        offer_id = hashlib.sha256(f"{tier}\0{package.folder}\0{package.address}".encode()).hexdigest()[:16]
        payload = json.dumps({name: base64.b64encode(content).decode("ascii")
                              for name, content in package.files.items()}, sort_keys=True)
        with self._open() as conn:
            row = conn.execute("SELECT state FROM offers WHERE id=?", (offer_id,)).fetchone()
            # The same bytes may come over the other channel too: a decision is about them, not the way.
            decided = set() if asked else {found["state"] for found in conn.execute(
                "SELECT state FROM offers WHERE folder=? AND address=?", (package.folder, package.address))}
            if installed == package.address:
                conn.execute("DELETE FROM offers WHERE id=? AND state='pending'", (offer_id,))
                return "already_here"
            if "rejected" in decided:
                return "already_rejected"
            if "installed" in decided and installed is None:
                return "removed_here"              # the owner took it away since: not offered again
            if "installed" in decided and came_as == package.address:
                return "changed_here"              # the owner edited this very version: theirs stays
            if row is None:
                # What this source sent before about this folder is out of date.
                conn.execute("DELETE FROM offers WHERE tier=? AND folder=? AND source=? AND state='pending'",
                             (tier, package.folder, source))
            count, size = conn.execute("SELECT count(*), coalesce(sum(length(files)),0) FROM offers "
                                       "WHERE state='pending' AND id<>?", (offer_id,)).fetchone()
            if count >= MAX_OFFERS or size + len(payload) > MAX_INBOX_BYTES:
                raise TransferRefused("inbox_full", "too many offers wait on this hub; decide some first", status=507)
            state = row["state"] if row is not None else None
            conn.execute(f"INSERT OR REPLACE INTO offers ({', '.join(_COLUMNS)}) "  # nosec B608 - fixed names
                         f"VALUES ({', '.join('?' * len(_COLUMNS))})",
                         (offer_id, tier, package.folder, package.address, source, source_label, package.author,
                          json.dumps(package.provenance), "pending", time.time(), None, "", payload))
            # Decided rows are only a memory of the decision; the oldest go first.
            conn.execute("DELETE FROM offers WHERE state='installed' AND id NOT IN (SELECT id FROM offers "
                         "WHERE state='installed' ORDER BY decided_at DESC LIMIT ?)", (MAX_OFFERS * 4,))
        return "already_offered" if state == "pending" else "offered"

    def sent_by(self, source: str, folder: str) -> list[dict]:
        """What another of the owner's hubs sent for ``folder``, whatever was decided about it."""
        return [row for row in self.rows() if (row["tier"], row["source"], row["folder"]) == ("devices", source, folder)]

    def note_withdrawn(self, rows: list[dict], at: float, *, drop_waiting: bool) -> None:
        """Remember that the withdrawal of ``at`` was carried out for these rows, so that it is
        carried out once; ``drop_waiting`` takes away what still waits for a decision."""
        with self._open() as conn:
            for row in rows:
                if row["state"] == "pending" and drop_waiting:
                    conn.execute("DELETE FROM offers WHERE id=? AND state='pending'", (row["id"],))
                    continue
                provenance = {**json.loads(row["provenance"]), "withdrawn_at": repr(at)}
                conn.execute("UPDATE offers SET state=CASE state WHEN 'installed' THEN 'withdrawn' ELSE state END,"
                             " provenance=? WHERE id=?", (json.dumps(provenance), row["id"]))

    def decide(self, offer_id: str, address: str, state: str, *, kept_copy: str = "") -> None:
        with self._open() as conn:
            if state == "forgotten":
                done = conn.execute("DELETE FROM offers WHERE id=? AND address=? AND state<>'pending'",
                                    (offer_id, address))
            else:
                done = conn.execute("UPDATE offers SET state=?, decided_at=?, kept_copy=?, files=NULL "
                                    "WHERE id=? AND address=? AND state='pending'",
                                    (state, time.time(), kept_copy, offer_id, address))
            if done.rowcount != 1:
                raise TransferRefused("offer_changed", "this offer changed since you read it; read it again")
            if state != "forgotten":           # the same skill from the other channel is decided with it
                conn.execute("DELETE FROM offers WHERE address=? AND state='pending' AND folder="
                             "(SELECT folder FROM offers WHERE id=?)", (address, offer_id))


def _files_of(row: dict) -> dict[str, bytes]:
    if not row.get("files"):
        raise TransferRefused("already_decided", f"this offer was already {row.get('state')}")
    files = {name: base64.b64decode(data) for name, data in json.loads(row["files"]).items()}
    if address_of(files) != row["address"]:
        raise TransferRefused("address_mismatch", "the stored files are not the ones that were offered")
    _check_paths(files)
    return files


# -- review and install --------------------------------------------------------------------

def _local(skills_dir: Path, folder: str) -> tuple[Path, str | None, dict[str, bytes]]:
    """The folder an offer would take, its fingerprint now (None: free) and its files."""
    target = Path(skills_dir) / folder
    if not target.exists() and not target.is_symlink():
        return target, None, {}
    try:
        found = signing.source_snapshot(target)
    except OSError as exc:
        raise TransferRefused("local_unreadable", f"the folder {folder} on this hub holds a link or a file that "
                                                  "cannot be read; move it away first") from exc
    return target, found.fingerprint, {item.relative_path: item.content for item in found.files}


def installed_address(skills_dir: Path, folder: str) -> str | None:
    """The address the skill in ``folder`` would be sent under; None when there is none."""
    try:
        _target, fingerprint, files = _local(skills_dir, folder)
    except TransferRefused:
        return ""
    return None if fingerprint is None else address_of(_content(files)[0])


def _collision(skills_dir: Path, folder: str, files: dict[str, bytes], loader) -> dict:
    """Which installed skill the offer meets, and whether it may take that place at all."""
    from .loader import SKILLS_DIR, loader_name, name_holder

    target, fingerprint, local = _local(skills_dir, folder)
    registers_as = loader_name(target, files["SKILL.md"]) or folder
    out: dict[str, Any] = {"registers_as": label(registers_as), "local": fingerprint, "blocked": "", "warnings": []}
    holder = name_holder(registers_as, except_dir=target, extra_roots=[skills_dir],
                         registry=getattr(loader, "skills", None))
    if holder is not None:
        out["blocked"] = "name_taken"
        out["warnings"].append(f"the name {label(registers_as)} already belongs to the skill in the folder "
                               f"{holder.name} on this hub: remove or rename that one first")
    if fingerprint is not None and (target / "PENDING_REVIEW").exists():
        out["warnings"].append(f"the skill in the folder {folder} is not in use: it waits for your review. "
                               "Approving replaces it, keeps a copy and switches the new one on")
    elif fingerprint is not None:
        mine = shared_by(target)
        whose = ("came from another hub" if mine else "is your own or was installed here")
        out["warnings"].append(f"a skill in the folder {folder} is already installed; it {whose}. Approving "
                               "replaces it and keeps a copy")
        if mine and mine["address"] and mine["address"] != fingerprint:
            out["warnings"].append("you changed that skill after it was installed")
    elif target.parent.resolve() != SKILLS_DIR.resolve():
        shipped = next((entry.name for entry in SKILLS_DIR.iterdir()
                        if entry.is_dir() and loader_name(entry) == registers_as), None) if SKILLS_DIR.is_dir() else None
        if shipped is not None:
            out["warnings"].append(f"Nerva ships a skill with the name {label(registers_as)}; this one would "
                                   "take its place")
    changes = {"added": sorted(files.keys() - local.keys()), "removed": sorted(local.keys() - files.keys()),
               "changed": sorted(name for name in files.keys() & local.keys() if files[name] != local[name])}
    out["changes"] = changes if fingerprint is not None else None
    return out


def review(inbox: SkillInbox, offer_id: str, skills_dir: Path, loader) -> dict:
    """Everything an approval would install, whole: nothing of it is cut short."""
    from ..code_guidance import scan_tree
    from ..security.quarantine import detect_injection_normalized, unseen_characters
    from .loader import SkillLoader

    row = inbox.get(offer_id)
    files = _files_of(row)
    shown, notes = [], []
    for name in sorted(files, key=lambda n: (n != "SKILL.md", n)):
        content = files[name]
        entry = {"path": name, "size": len(content), "sha256": hashlib.sha256(content).hexdigest(), "text": None}
        try:
            entry["text"] = content.decode("utf-8")
        except UnicodeDecodeError:
            entry["binary"] = True
            notes.append(f"{name} is not text and cannot be shown; only its sha256 is")
        if entry["text"] is not None and unseen_characters(entry["text"]) - {"\r"}:
            entry["hidden_characters"] = True
            notes.append(f"{name} holds characters that do not show")
        if entry["text"] is not None and detect_injection_normalized(entry["text"]):
            notes.append(f"{name} holds text that tries to give the model orders")
        shown.append(entry)
    with tempfile.TemporaryDirectory(prefix="nerva-offer-") as tmp:
        _write_tree(Path(tmp), files)
        findings = scan_tree(Path(tmp))
        parsed = SkillLoader.__new__(SkillLoader)._parse_manifest(Path(tmp) / "SKILL.md", source_bytes=files["SKILL.md"])
    provenance = json.loads(row["provenance"])
    from .loader import Skill

    skill = Skill(str(parsed.get("name") or row["folder"]), Path(row["folder"]), parsed)
    meets = _collision(skills_dir, row["folder"], files, loader)
    scan = package_scan.review(package_scan.files_of(files))
    if scan["decision"] == package_scan.BLOCK:
        meets["blocked"] = "scan_dangerous"
        meets["warnings"].insert(0, _dangerous(scan))
    declared = parsed.get("license")
    return {**public(row), "name": label(declared_name(files["SKILL.md"]) or row["folder"]),
            "description": label(skill.description, 1024), "version": label(str(skill.version)),
            "license": label(declared) if isinstance(declared, str) and label(declared)
            else provenance.get("license", ""),
            "license_files": [n for n in sorted(files) if n.rsplit("/", 1)[-1].upper().startswith(("LICENSE", "LICENCE",
                                                                                                "COPYING"))],
            "asks_for": {"runs_code": "main.py" in files, "agents": list(skill.agents or []),
                         "commands": [str(c.get("command")) for c in skill.commands_meta if isinstance(c, dict)],
                         "requires": list(skill.requires or []), "apps": list(skill.requires_apps or []),
                         "settings": list(skill.required_env or [])},
            "files": shown, "scan": scan, "code_warnings": findings, "notes": notes, **meets}


def _dangerous(report: dict | None) -> str:
    why = f": {label(package_scan.refusal_text(report), 300)}" if report and report.get("findings") else ""
    return f"the package check refuses it{why}"


def _came_from(row: dict) -> str:
    return DOCUMENT_TIER if row["tier"] == DOCUMENT_TIER else f"shared:{row['tier']}"


def _install_marker(row: dict, install_id: str) -> str:
    if row["tier"] == DOCUMENT_TIER:
        return f"source={DOCUMENT_TIER}\ninstall={install_id}\naddress={row['address']}\n"
    author = row["author"]
    tier = "org" if row["tier"] == "org" or author else "devices"
    return (f"source=shared\ninstall={install_id}\ntier={tier}\nauthor={author}\n"
            f"device={label(row['source_label'] or row['source'])}\naddress={row['address']}\n")


def _admit(row: dict, files: dict[str, bytes], gate) -> package_scan.Admission:
    """The package check of these exact bytes, crossed with the install itself."""
    try:
        return package_scan.admit(package_scan.files_of(files), name=row["folder"], source=_came_from(row),
                                  trust=package_scan.OWNER_REVIEWED, gate=gate)
    except package_scan.PackageRefused as exc:
        if exc.reason == "scan_dangerous":
            raise TransferRefused(exc.reason, _dangerous(exc.scan.as_dict() if exc.scan else None), status=422) from exc
        if exc.reason == "scan_unavailable":
            raise TransferRefused(exc.reason, "the package could not be checked, so it was not installed",
                                  status=503) from exc
        raise TransferRefused(exc.reason, "the action kernel did not allow this install", status=403) from exc


def public(row: dict) -> dict:
    """An offer without its files: what a list shows."""
    tier, author = row["tier"], row["author"]
    return {"id": row["id"], "tier": tier, "folder": row["folder"], "address": row["address"],
            "source": label(row["source"], 80), "source_label": label(row["source_label"], 80), "author": author,
            "label": f"[org-shared: by {author or 'unknown'}]" if tier == "org" or author else "",
            "provenance": {key: value for key, value in json.loads(row["provenance"]).items() if key != "withdrawn_at"},
            "state": row["state"], "received_at": row["received_at"],
            "decided_at": row["decided_at"], "kept_copy": row["kept_copy"]}


def _write_tree(root: Path, files: dict[str, bytes]) -> None:
    for name, content in files.items():
        dest = root.joinpath(*name.split("/"))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)


def recover_interrupted(skills_dir: Path) -> list[str]:
    """Put back a skill whose replacement was cut short by a crash; drop finished leftovers."""
    with _INSTALL_LOCK:                         # never the replacement that is running now
        return _recover(Path(skills_dir))


def _recover(skills_dir: Path) -> list[str]:
    from .importer import _is_plain_dir, _publish_stage_no_replace

    restored: list[str] = []
    try:
        stages = [p for p in sorted(skills_dir.glob(f"{_STAGE_PREFIX}*")) if _is_plain_dir(p)]
    except OSError:
        return restored
    for stage in stages:
        old = stage / "old"
        try:
            waiting = [p for p in old.iterdir() if _is_plain_dir(p)] if _is_plain_dir(old) else []
            for folder in waiting:
                target = skills_dir / folder.name
                if not target.exists() and not target.is_symlink():
                    with mutation_ledger.mutation(target, "undo_interrupted_install", actor="nerva"):
                        _publish_stage_no_replace(folder, target)
                    restored.append(folder.name)
                    logger.warning("an interrupted skill replacement was undone")
            shutil.rmtree(stage)                # a folder still in it has its copy among the backups
        except OSError:
            logger.warning("could not finish an interrupted skill replacement", exc_info=True)
    return restored


def _keep_copy(target: Path, fingerprint: str) -> str:
    from agents.core.paths import data_path

    from .pinned_update import BACKUP_PARTS

    parent = Path(data_path(*BACKUP_PARTS)) / target.name
    copy = None
    try:
        parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        copy = Path(tempfile.mkdtemp(prefix=f"{stamp}-shared-", dir=parent))
        shutil.copytree(target, copy, symlinks=True, dirs_exist_ok=True)
        if signing.source_snapshot(copy).fingerprint != fingerprint:
            raise OSError("the folder changed while it was copied")
        return str(copy)
    except (OSError, shutil.Error) as exc:
        if copy is not None:
            shutil.rmtree(copy, ignore_errors=True)
        raise TransferRefused("copy_failed", "the installed skill could not be copied aside, so nothing was changed",
                              status=503) from exc


def _swap_in(new: Path, old: Path, target: Path, local: str | None) -> None:
    """Put ``new`` where ``target`` is; whatever goes wrong, ``target`` is as it was."""
    from .importer import _publish_stage_no_replace

    if local is not None:
        os.rename(target, old)
    try:
        if local is not None and signing.source_snapshot(old).fingerprint != local:
            raise TransferRefused("local_changed", f"the installed {target.name} changed during the install; "
                                                   "it was left as it is")
        _publish_stage_no_replace(new, target)
    except BaseException:
        if local is not None and not target.exists():
            os.rename(old, target)
        raise


def approve(inbox: SkillInbox, offer_id: str, address: str, *, skills_dir: Path, loader, replace: str = "",
            gate=None) -> dict:
    """Install exactly the package the owner read, and switch it on.

    ``address`` is the one the review showed. ``replace`` is the fingerprint of the installed
    folder the review showed, needed when there is one."""
    from ..acquisition.promotion import cross_skill_gate, hub_skill_kernel_gate
    from .loader import EXTERNAL_SOURCE_MARKER, install_id_of

    skills_dir = Path(skills_dir)
    with _INSTALL_LOCK:
        recover_interrupted(skills_dir)
        row = inbox.get(offer_id)
        files = _files_of(row)
        if address != row["address"]:
            raise TransferRefused("offer_changed", "this offer changed since you read it; read it again")
        meets = _collision(skills_dir, row["folder"], files, loader)
        if meets["blocked"]:
            raise TransferRefused(meets["blocked"], meets["warnings"][0])
        local = meets["local"]
        if local is not None and not replace:
            raise TransferRefused("would_replace", f"{row['folder']} is already installed; approve the replacement")
        if replace != (local or ""):
            raise TransferRefused("local_changed", f"the installed {row['folder']} changed since you read this; "
                                                   "read the offer again")
        author = row["author"]
        request = {"kind": "skill.install", "action": "install", "name": row["folder"],
                   "source": _came_from(row), "address": address, "author": author, "replaces": local or "",
                   "requested_by": "owner", "risk_tier": 3, "reversible": True, "approval_mode": "owner"}
        kernel = gate or hub_skill_kernel_gate("skill.install", title=(
            "Install a skill made from a document" if row["tier"] == DOCUMENT_TIER
            else "Install a skill shared by another hub"))
        admission = _admit(row, files, lambda scanned: cross_skill_gate(kernel, {**request, **scanned}))

        target = skills_dir / row["folder"]
        kept, stage = "", None
        try:
            kept = _keep_copy(target, local) if local is not None else ""
            install_id = (install_id_of(target) if local is not None else "") or uuid.uuid4().hex
            stage = Path(tempfile.mkdtemp(prefix=_STAGE_PREFIX, dir=skills_dir))
            new, old = stage / "new" / row["folder"], stage / "old" / row["folder"]
            new.mkdir(parents=True)
            old.parent.mkdir()
            _write_tree(new, files)
            (new / EXTERNAL_SOURCE_MARKER).write_text(_install_marker(row, install_id), encoding="utf-8")
            (new / "PENDING_REVIEW").write_text(f"source={_came_from(row)}\naddress={address}\n", encoding="utf-8")
            if signing.source_snapshot(new).fingerprint != address:
                raise TransferRefused("write_failed", "the files on disk are not the ones you read; nothing was changed",
                                      status=503)
            with mutation_ledger.mutation(target, "install", actor="owner", origin=_came_from(row),
                                          skill=meets["registers_as"]):
                _swap_in(new, old, target, local)
            admission.placed("held_for_review")
        except mutation_ledger.SkillLedgerError as exc:
            raise TransferRefused("ledger_unavailable", "the change could not be recorded, so nothing was changed",
                                  status=503) from exc
        except OSError as exc:
            logger.warning("a shared skill could not be put in place", exc_info=True)
            raise TransferRefused("write_failed", "the skill could not be put in place; nothing was changed",
                                  status=503) from exc
        finally:
            admission.close()
            if stage is not None and (target.exists() or not (stage / "old" / row["folder"]).exists()):
                shutil.rmtree(stage, ignore_errors=True)
        try:
            inbox.decide(offer_id, address, "installed", kept_copy=kept)
        except (OSError, sqlite3.Error, TransferRefused):
            # The skill is in place; the next pull finds it there and drops the offer.
            logger.warning("the decision about a shared skill could not be written down", exc_info=True)

        # An approval of the replaced bytes says nothing about these.
        loader.revoke_approval(target)
        loader._load_skill(target)
        name = meets["registers_as"] if meets["registers_as"] in loader.skills else row["folder"]
        active = bool(loader.approve_generated_skill(name, address))
        out = {"ok": True, "installed": row["folder"], "name": name, "address": address, "active": active,
               "kept_copy": kept}
        if not active:
            out["reason"] = str(getattr(loader, "last_approval_refusal", "") or "not_approved")
            out["message"] = "installed but still waiting for review: open Pending Skills to switch it on"
        else:
            from .. import safe_mode

            if safe_mode.enabled():
                out.update(active=False, reason="safe_mode", message="approved; it loads on the next normal start")
        return out


# -- taking an approval back -----------------------------------------------------------------

def withdraw(target: Path, *, loader=None, actor: str = "owner", why: str = "owner") -> dict:
    """Take the approval of the installed skill in ``target`` back. Its files stay; it waits for a
    review like a skill nobody approved yet, for every agent and conversation and after a restart.

    The mark in the folder decides, so it is written first. A skill ledger that cannot record it
    does not keep a skill in use: ``recorded`` says so instead. Without ``loader`` the approval
    registry of this hub is used, and a running hub loads the folder again when its next turn
    begins (:func:`load_check.refresh`)."""
    from .approval import SkillApprovalStore

    target = Path(target)
    with _INSTALL_LOCK:
        if not (target / "SKILL.md").is_file() or target.is_symlink():
            raise TransferRefused("not_installed", f"no skill is installed in the folder {target.name}", status=404)
        already = (target / "PENDING_REVIEW").is_file()
        recorded = True
        with contextlib.ExitStack() as entry:
            if not already:
                try:
                    entry.enter_context(mutation_ledger.mutation(
                        target, "withdraw", actor=actor, approvals=getattr(loader, "_approval_store", None)))
                except mutation_ledger.SkillLedgerError:
                    recorded = False
                    logger.warning("the withdrawal of a skill could not be written to the skill ledger", exc_info=True)
                try:
                    mark = target / "PENDING_REVIEW"
                    if mark.is_symlink():
                        mark.unlink()
                    mark.write_text(f"withdrawn_by={why}\n", encoding="utf-8")
                except OSError as exc:
                    raise TransferRefused("write_failed", f"the skill folder {target.name} could not be changed, so the "
                                          "skill is still in use", status=503) from exc
            try:
                (loader._approval_store if loader is not None else SkillApprovalStore()).revoke(target)
            except Exception:
                logger.warning("the approval row of a withdrawn skill could not be removed; the mark in its folder "
                               "keeps it out of use", exc_info=True)
        if loader is not None:
            loader._load_skill(target, discovery_root=target.parent)
    return {"ok": True, "folder": target.name, "already": already, "recorded": recorded}


def withdraw_received(inbox: SkillInbox, skills_dir: Path, *, source: str, folder: str, at: float, source_label: str,
                      sent_again: bool) -> bool:
    """Carry out the withdrawal another of the owner's hubs sent (``source`` withdrew ``folder`` at
    ``at``): the skill that came from there waits for review here, and an offer that nobody decided
    yet is dropped. Only what that hub sent is touched, and each withdrawal counts once: a skill this
    owner approves again afterwards stays approved. Returns whether an installed skill was stopped."""
    rows = inbox.sent_by(source, folder)
    if not rows or any(float(json.loads(row["provenance"]).get("withdrawn_at", "-inf")) >= at for row in rows):
        return False                          # one clock wrote them all: an older one is an old message
    target = Path(skills_dir) / folder
    here = shared_by(target)
    held = False
    if here.get("tier") == "devices" and any(row["state"] in ("installed", "withdrawn") and row["address"] == here["address"]
                                             for row in rows):
        held = not withdraw(target, actor="device", why=f"device:{label(source_label) or source}")["already"]
    inbox.note_withdrawn(rows, at, drop_waiting=not sent_again)
    return held
