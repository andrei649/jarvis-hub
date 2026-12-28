"""
marketplace.py — Dynamic Skill sharing registry & Agent Marketplace.
Provides SQLite DB persistence, ZIP packaging/unpacking, and dynamic loader integration.
"""

import hashlib
import io
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

from agents.core import archive_safe
from agents.core.archive_safe import ArchiveLimits
from agents.core.automation_contracts import (
    ContractTemplate,
    contract_denial,
    field_present,
    one_of,
    predicate,
)
from agents.core.paths import data_path
from agents.core.persistence.migrations import apply_migrations

from . import mutation_ledger, package_scan, signing
from .loader import (
    EXTERNAL_SOURCE_MARKER,
    OWNER_APPROVED_MARKER,
    SkillLoader,
    install_id_of,
    loader_name,
    name_holder,
)
from .skill_history import SkillHistory
from .validate import Problem, SkillDocumentInvalid, declared_name, require_valid

logger = logging.getLogger("jarvis.skills.marketplace")

# H503 bomb caps for an uploaded / registry skill package. A skill is code, a manifest
# and a few assets; anything past these is not a skill package. archive_safe also
# clamps the byte budget to the free space on the skills volume.
SKILL_PACKAGE_LIMITS = ArchiveLimits(max_members=5_000, max_bytes=256 * 1024 * 1024)
_STAGING_PREFIX = ".nerva-install-"
# A staging dir untouched for this long belongs to a killed install, not a running one.
_ABANDONED_STAGING_SECONDS = 3600.0


def _v1_moderation_columns(conn: sqlite3.Connection) -> None:
    """v1 — moderation/signature columns. Guarded for older DBs that predate them
    (no-op on fresh DBs whose CREATE TABLE already declares them)."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(marketplace_skills)").fetchall()}
    if "review_status" not in cols:
        conn.execute("ALTER TABLE marketplace_skills ADD COLUMN review_status TEXT NOT NULL DEFAULT 'pending'")
    if "signature" not in cols:
        conn.execute("ALTER TABLE marketplace_skills ADD COLUMN signature TEXT DEFAULT ''")


def _v2_version_archive(conn: sqlite3.Connection) -> None:
    """v2 — retain prior package snapshots so a publish can be rolled back. Purely
    additive: a new table only (``marketplace_skills`` is untouched), so existing
    rows and the publish/install flow are unchanged until a rollback is requested."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS marketplace_skill_versions (
            name TEXT NOT NULL,
            version TEXT NOT NULL,
            description TEXT,
            author TEXT,
            agents TEXT,
            requires TEXT,
            package_zip BLOB NOT NULL,
            published_at TEXT NOT NULL,
            review_status TEXT NOT NULL DEFAULT 'pending',
            signature TEXT DEFAULT '',
            archived_at TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_skill_versions_name ON marketplace_skill_versions(name)")


def _v3_acquired_metadata(conn: sqlite3.Connection) -> None:
    """H32.5 — metadata-only index for sandbox-only acquired packages."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS marketplace_acquired_skills (
            name TEXT PRIMARY KEY,
            version TEXT NOT NULL,
            description TEXT NOT NULL,
            author TEXT NOT NULL,
            execution_mode TEXT NOT NULL,
            package_hash TEXT NOT NULL,
            receipt_hash TEXT NOT NULL,
            runtime_image TEXT NOT NULL,
            signature_json TEXT NOT NULL,
            indexed_at TEXT NOT NULL,
            review_status TEXT NOT NULL DEFAULT 'approved'
        )
    """)


def _v4_publish_targets(conn: sqlite3.Connection) -> None:
    """H352 — the repositories a skill may be published to and what was published there
    (:mod:`.publish_targets`). ``package_zip`` holds the approved bytes until the pull
    request is open; afterwards the repository has them."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS marketplace_publish_targets (
            id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            task_id INTEGER,
            detail TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS marketplace_publications (
            id TEXT PRIMARY KEY,
            target TEXT NOT NULL,
            folder TEXT NOT NULL,
            state TEXT NOT NULL,
            task_id INTEGER,
            detail TEXT NOT NULL,
            package_zip BLOB
        )
    """)


# Forward-only, append-only. Never edit/reorder a shipped entry — only append.
_MIGRATIONS = [_v1_moderation_columns, _v2_version_archive, _v3_acquired_metadata, _v4_publish_targets]

# Prior package snapshots retained per skill (oldest pruned on archive).
_VERSION_KEEP = 20

# Locate the DB under memory_logs/
DB_PATH = data_path("marketplace.db")

# Review states for the moderation gate (H12.12, anti-ClawHub supply chain).
REVIEW_PENDING = "pending"
REVIEW_APPROVED = "approved"
REVIEW_REJECTED = "rejected"


def _skill_name_safe(view, now) -> bool:
    name = str(view.get("name") or "").strip()
    return bool(name and name not in (".", "..")
                and "/" not in name and "\\" not in name and "\x00" not in name)


def _skill_install_contract_template() -> ContractTemplate:
    return ContractTemplate(
        kind="skill.install",
        description="Skill marketplace publish/install/uninstall supply-chain gate.",
        constraints=(
            field_present("action", "name"),
            one_of("action", {"publish", "install", "uninstall"}),
            predicate("skill_name_safe", _skill_name_safe, reason="invalid_skill_name"),
        ),
    )


SKILL_INSTALL_CONTRACT_KIND = "skill.install"
SKILL_INSTALL_CONTRACT = _skill_install_contract_template()


def _require_reviewed() -> bool:
    """When set, only skills moderated to 'approved' may be installed."""
    from agents.core.env_config import env_flag
    return env_flag("JARVIS_REQUIRE_REVIEWED_SKILLS")


class BrokerOnlyInstall(PermissionError):
    """An acquired package was sent to the in-process install path.

    A distinct type because the refusal has nothing to do with moderation or
    signatures: the caller used the wrong endpoint for this kind of package.
    Both refusals used to be a bare ``PermissionError``, so the API reported
    "blocked by moderation/signature policy" for a package that had passed every
    such check — and no amount of moderating it would ever have helped.
    """


class StaleMarketplaceRevision(ValueError):
    """The selected package, review state, or local source changed."""


class PackageLayout(ValueError):
    """Where the package has its SKILL.md is wrong. The text is one of a few fixed sentences,
    nothing of the package's own, so it is shown to the owner."""


class SkillMarketplace:
    # H507 — what the last install's code looks like (warn-only; never blocks).
    last_install_warnings = mutation_ledger.PerThread(list)

    def __init__(self, skills_dir: Optional[str] = None, db_path: Optional[str] = None,
                 *, history: Optional[SkillHistory] = None, clock=None):
        if skills_dir is None:
            # Default resolution (was CWD-relative "skills"): installed skills are
            # personal content, so they go to the user data home when one is
            # active; otherwise the app-root skills tree (repo-root anchored —
            # identical to before when running from the checkout).
            from agents.core.paths import app_root, user_skills_dir
            skills_dir = user_skills_dir() or (app_root() / "skills")
        self.skills_dir = Path(skills_dir)
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = Path(db_path) if db_path else DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # Guard concurrent publish/install from async task runners (H7.4).
        self._lock = threading.RLock()
        # H332 — the package scans and what each install decided, beside the registry.
        self.scans = package_scan.ScanStore(self.db_path.with_name("skill_scans.db"))
        # H349 — the folder the last install created (None when it replaced its own
        # earlier install): a new skill, for the usage sidecar.
        self.last_created: Optional[Path] = None
        # 0.58 wiring: when a version-history ledger is attached, publish/install/
        # uninstall are recorded so a rollback target can be derived. Opt-in;
        # None → behaviour is byte-identical to before.
        self._history = history
        self._clock = clock or time.time
        self._init_db()

    def _record_history(self, name: str, version: str, action: str) -> None:
        """Best-effort version-history record (no-op without a ledger; a ledger
        hiccup never breaks the publish/install/uninstall it accompanies)."""
        if self._history is None or not name or not version:
            return
        try:
            self._history.record(str(name), str(version), action, now=self._clock())
        except Exception:
            logger.debug("skill history record failed", exc_info=True)

    def _enforce_skill_contract(self, action: str, name: str, **payload) -> None:
        contract_payload = {
            "kind": SKILL_INSTALL_CONTRACT_KIND,
            "action": action,
            "name": name,
            **payload,
        }
        try:
            decision = SKILL_INSTALL_CONTRACT.evaluate(contract_payload, now=self._clock())
        except Exception as exc:
            logger.warning("skill marketplace contract evaluation failed", exc_info=True)
            raise PermissionError("contract_error") from exc
        reason = contract_denial(decision)
        if reason:
            raise PermissionError(reason)

    def history_view(self, name: Optional[str] = None) -> dict:
        """Read the 0.58 version-history ledger: events + stats (and, for one skill,
        its current/rollback-target version). When no ledger is attached
        (``JARVIS_SKILL_HISTORY`` unset) this reports ``enabled: False`` with empty
        data — the read surface degrades cleanly rather than erroring."""
        if self._history is None:
            return {"enabled": False, "events": [],
                    "stats": {"total": 0, "skills": 0, "by_action": {}}}
        out = {
            "enabled": True,
            "events": self._history.history(name),
            "stats": self._history.stats(),
        }
        if name:
            out["name"] = name
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            try:
                with self._lock:
                    conn.execute("BEGIN")
                    current = conn.execute("SELECT version FROM marketplace_skills WHERE name = ?",
                                           (name,)).fetchone()
                    prior = conn.execute(
                        "SELECT version FROM marketplace_skill_versions WHERE name = ? "
                        "ORDER BY archived_at DESC, rowid DESC LIMIT 1", (name,)).fetchone()
                    out["current_version"] = current[0] if current else None
                    out["rollback_target"] = prior[0] if prior else None
            finally:
                conn.close()
        return out

    @staticmethod
    def _revision(conn: sqlite3.Connection, table: str, row: sqlite3.Row) -> dict:
        digest = hashlib.sha256()
        with conn.blobopen(table, "package_zip", row["rowid"], readonly=True) as blob:
            while chunk := blob.read(1024 * 1024):
                digest.update(chunk)
        package_sha = digest.hexdigest()
        fields = {key: row[key] for key in (
            "name", "version", "description", "author", "agents", "requires",
            "published_at", "review_status", "signature")}
        revision = hashlib.sha256(json.dumps(
            {**fields, "sha256": package_sha}, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")).hexdigest()
        return {"revision": revision, "sha256": package_sha,
                "version": row["version"], "published_at": row["published_at"],
                "review_status": row["review_status"], "signed": bool(row["signature"]),
                "agents": [part for part in (row["agents"] or "").split(",") if part],
                "requires": [part for part in (row["requires"] or "").split(",") if part],
                "description": row["description"], "author": row["author"]}

    def versions_view(self, name: str) -> dict:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            with self._lock:
                conn.execute("BEGIN")
                current = conn.execute(
                    "SELECT rowid, name, version, description, author, agents, requires, "
                    "published_at, review_status, signature FROM marketplace_skills WHERE name = ?",
                    (name,)).fetchone()
                if current is None:
                    raise FileNotFoundError(f"Skill '{name}' not found in registry database.")
                archived = conn.execute(
                    "SELECT rowid, name, version, description, author, agents, requires, "
                    "published_at, review_status, signature FROM marketplace_skill_versions "
                    "WHERE name = ? ORDER BY archived_at DESC, rowid DESC LIMIT ?",
                    (name, _VERSION_KEEP)).fetchall()
                return {"name": name, "current": self._revision(conn, "marketplace_skills", current),
                        "archived": [self._revision(conn, "marketplace_skill_versions", row)
                                     for row in archived]}
        finally:
            conn.close()

    def _registry_version(self, name: str) -> Optional[str]:
        """The version a skill is registered at, or None if not registered."""
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            with self._lock:
                row = conn.execute(
                    "SELECT version FROM marketplace_skills WHERE name = ?", (name,)
                ).fetchone()
            return row["version"] if row else None
        finally:
            conn.close()

    def _archive_current(self, conn: sqlite3.Connection, name: str) -> None:
        """Snapshot the current ``marketplace_skills`` row for *name* into the version
        archive so a later publish/rollback can restore it. A no-op when the skill has
        no current row (e.g. a first publish). Bounded: only the most recent
        ``_VERSION_KEEP`` snapshots per skill survive (oldest pruned).

        Operates on the caller's already-open *conn*, inside the caller's lock and
        transaction, so the archive + replace commit atomically."""
        conn.row_factory = sqlite3.Row
        cur = conn.execute(
            "SELECT name, version, description, author, agents, requires, package_zip, "
            "published_at, review_status, signature FROM marketplace_skills WHERE name = ?",
            (name,),
        ).fetchone()
        if cur is None:
            return
        conn.execute(
            "INSERT INTO marketplace_skill_versions "
            "(name, version, description, author, agents, requires, package_zip, "
            "published_at, review_status, signature, archived_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cur["name"], cur["version"], cur["description"], cur["author"], cur["agents"],
             cur["requires"], cur["package_zip"], cur["published_at"], cur["review_status"],
             cur["signature"], datetime.now(timezone.utc).isoformat()),
        )
        # Bound the archive: keep the most recent _VERSION_KEEP for this skill. rowid
        # breaks ties when two snapshots share an archived_at (sub-second republish).
        conn.execute(
            "DELETE FROM marketplace_skill_versions WHERE name = ? AND rowid NOT IN ("
            "SELECT rowid FROM marketplace_skill_versions WHERE name = ? "
            "ORDER BY archived_at DESC, rowid DESC LIMIT ?)",
            (name, name, _VERSION_KEEP),
        )

    def restore_prior_package(self, skill_name: str, *, expected_revision: str | None = None,
                              target_revision: str | None = None) -> dict:
        """Roll a skill's marketplace package back to its most recently archived prior
        version (0.58 Pack Manager). The *current* package is archived first, so a
        rollback is **reversible** — calling again rolls forward. The restored package
        replaces the registry row but is **not** installed; ``install_skill`` re-deploys
        it, so the moderation/signature gate still applies on the way back.

        Returns ``{ok: True, name, restored_version, previous_version}``; ``ok: False``
        with a ``reason`` when the skill isn't registered or has no archived prior."""
        name = (skill_name or "").strip()
        if not name:
            return {"ok": False, "error": "skill name required"}
        restored_version = previous_version = None
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=60)
        try:
            conn.row_factory = sqlite3.Row
            with self._lock:
                conn.execute("BEGIN IMMEDIATE")
                current = conn.execute(
                    "SELECT rowid, name, version, description, author, agents, requires, "
                    "published_at, review_status, signature FROM marketplace_skills WHERE name = ?", (name,)
                ).fetchone()
                if current is None:
                    return {"ok": False, "error": f"skill '{name}' not in registry"}
                if expected_revision is not None and self._revision(
                        conn, "marketplace_skills", current)["revision"] != expected_revision:
                    raise StaleMarketplaceRevision("current marketplace revision changed")
                if target_revision is None:
                    prior = conn.execute(
                        "SELECT rowid, * FROM marketplace_skill_versions WHERE name = ? "
                        "ORDER BY archived_at DESC, rowid DESC LIMIT 1", (name,)).fetchone()
                else:
                    prior = None
                    for candidate in conn.execute(
                            "SELECT rowid, name, version, description, author, agents, requires, "
                            "published_at, review_status, signature FROM marketplace_skill_versions WHERE name = ? "
                            "ORDER BY archived_at DESC, rowid DESC LIMIT ?", (name, _VERSION_KEEP)):
                        if self._revision(conn, "marketplace_skill_versions", candidate)["revision"] == target_revision:
                            prior = conn.execute(
                                "SELECT rowid, * FROM marketplace_skill_versions WHERE rowid = ?",
                                (candidate["rowid"],)).fetchone()
                            break
                if prior is None:
                    if target_revision is not None:
                        raise StaleMarketplaceRevision("target marketplace revision changed")
                    return {"ok": False, "error": f"no prior version archived for '{name}'"}
                # Free the selected slot first so a full archive keeps every other choice.
                conn.execute("DELETE FROM marketplace_skill_versions WHERE rowid = ?", (prior["rowid"],))
                self._archive_current(conn, name)
                conn.execute(
                    "INSERT OR REPLACE INTO marketplace_skills "
                    "(name, version, description, author, agents, requires, package_zip, "
                    "published_at, review_status, signature) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (prior["name"], prior["version"], prior["description"], prior["author"],
                     prior["agents"], prior["requires"], prior["package_zip"],
                     prior["published_at"], prior["review_status"], prior["signature"]),
                )
                conn.commit()
                restored_version = prior["version"]
                previous_version = current["version"]
        finally:
            conn.close()
        self._record_history(name, restored_version, "rollback")
        return {"ok": True, "name": name, "restored_version": restored_version,
                "previous_version": previous_version}

    def _init_db(self):
        # check_same_thread=False: marketplace methods may be called from
        # asyncio.to_thread; the threading.Lock serialises all access (H7.4).
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS marketplace_skills (
                    name TEXT PRIMARY KEY,
                    version TEXT NOT NULL,
                    description TEXT,
                    author TEXT,
                    agents TEXT,
                    requires TEXT,
                    package_zip BLOB NOT NULL,
                    published_at TEXT NOT NULL,
                    review_status TEXT NOT NULL DEFAULT 'pending',
                    signature TEXT DEFAULT ''
                )
            """)
            conn.commit()
            # Versioned, forward-only schema migrations (H23.7), replacing the
            # former inline table_info/ALTER guards.
            apply_migrations(conn, _MIGRATIONS, name="marketplace")
        finally:
            conn.close()

    def publish_skill(self, skill_name: str) -> dict:
        """
        Pack a skill directory into a zip blob and save it in the marketplace DB.
        """
        self._enforce_skill_contract("publish", skill_name, source="local")
        skill_path = self.skills_dir / skill_name
        if not skill_path.exists() or not skill_path.is_dir():
            raise FileNotFoundError(f"Skill directory not found: {skill_path}")

        skill_file = skill_path / "SKILL.md"
        if not skill_file.exists():
            raise FileNotFoundError(f"SKILL.md manifest missing in: {skill_path}")

        # Sign the package so it ships a SKILL.sig the installer can verify (HMAC-keyed
        # when JARVIS_SKILL_SIGNING_KEY is set; H12.12). The signature is made on a staged
        # copy, never on the owner's tree (review-H318b m-7): sharing a skill is not
        # vouching for it, and a keyed SKILL.sig written in place would make an imported,
        # unvouched skill load as owner-vouched.
        #
        # The package is built from one snapshot of the source (review-H318d m-2): it
        # refuses a skill whose folder is a link, a member that is a link or not a regular
        # file, and a file that changed while it was read, as signing the source tree did,
        # and what is packed is the bytes it read, never a second read a link planted after
        # the check could redirect. The control markers it leaves out never ship.
        zip_buffer = io.BytesIO()
        with tempfile.TemporaryDirectory(prefix="nerva-publish-") as staging:
            staged = Path(staging) / skill_path.name
            snapshot = signing.source_snapshot(skill_path)
            # The row describes the SKILL.md the package ships: the snapshot's bytes, never
            # an earlier read of a file that could change before the snapshot (review-H318e n-5).
            manifest_bytes = snapshot.read_bytes("SKILL.md")
            if manifest_bytes is None:
                raise FileNotFoundError(f"SKILL.md manifest missing in: {skill_path}")
            # H350 — a package ships only a SKILL.md every hub reads as intended.
            require_valid(manifest_bytes)
            manifest = SkillLoader()._parse_manifest(skill_file, source_bytes=manifest_bytes)
            for item in snapshot.files:
                if item.kind != "file":
                    continue
                dest = staged / item.relative_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(item.content)
            staged.mkdir(parents=True, exist_ok=True)
            signature = signing.sign_skill(staged)
            files, _links = archive_safe.collect_regular_files(staged)
            with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zip_file:
                for file_path in files:
                    zip_file.write(file_path, file_path.relative_to(staged).as_posix())

        zip_data = zip_buffer.getvalue()

        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=60)
        try:
            with self._lock:
                conn.execute("BEGIN IMMEDIATE")
                # 0.58 rollback: snapshot the version about to be replaced so
                # restore_prior_package can bring it back. No-op on a first publish.
                self._archive_current(conn, manifest.get("name", skill_name))
                # Re-publishing resets the skill to 'pending' so a changed package
                # must be re-reviewed before it can be installed.
                conn.execute(
                    """
                    INSERT OR REPLACE INTO marketplace_skills
                    (name, version, description, author, agents, requires, package_zip, published_at, review_status, signature)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        manifest.get("name", skill_name),
                        manifest.get("version", "0.1.0"),
                        manifest.get("description", ""),
                        manifest.get("author", "unknown"),
                        ",".join(manifest.get("agents", [])),
                        ",".join(manifest.get("requires", [])),
                        zip_data,
                        datetime.now(timezone.utc).isoformat(),
                        REVIEW_PENDING,
                        signature,
                    )
                )
                conn.commit()
        finally:
            conn.close()

        logger.info(f"Published skill '{skill_name}' to marketplace registry.")
        self._record_history(manifest.get("name", skill_name),
                             manifest.get("version", "0.1.0"), "publish")
        return {
            "name": manifest.get("name", skill_name),
            "version": manifest.get("version", "0.1.0"),
            "author": manifest.get("author", "unknown"),
            "description": manifest.get("description", "")
        }

    def list_skills(self) -> List[dict]:
        """
        List all skills available in the marketplace registry.
        """
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            with self._lock:
                rows = conn.execute(
                    "SELECT name, version, description, author, agents, requires, published_at, review_status, signature FROM marketplace_skills"
                ).fetchall()
                acquired = conn.execute(
                    "SELECT name, version, description, author, execution_mode, "
                    "package_hash, receipt_hash, runtime_image, signature_json, "
                    "indexed_at, review_status FROM marketplace_acquired_skills"
                ).fetchall()
            regular = [
                {
                    "name": r["name"],
                    "version": r["version"],
                    "description": r["description"],
                    "author": r["author"],
                    "agents": r["agents"].split(",") if r["agents"] else [],
                    "requires": r["requires"].split(",") if r["requires"] else [],
                    "published_at": r["published_at"],
                    "review_status": r["review_status"] or REVIEW_PENDING,
                    "signed": bool(r["signature"]),
                    "execution_mode": "in_process",
                    # Whether POST /api/skills/marketplace/install can accept this
                    # row at all. Without it the listing looks uniform and a UI
                    # offers an install that the acquired rows below must refuse.
                    "installable": True,
                }
                for r in rows
            ]
            indexed = [
                {
                    "name": row["name"],
                    "version": row["version"],
                    "description": row["description"],
                    "author": row["author"],
                    "agents": [],
                    "requires": ["acquired-sandbox"],
                    "published_at": row["indexed_at"],
                    "review_status": row["review_status"],
                    "signed": bool(row["signature_json"]),
                    "execution_mode": row["execution_mode"],
                    "package_hash": row["package_hash"],
                    "receipt_hash": row["receipt_hash"],
                    "runtime_image": row["runtime_image"],
                    # An acquired package never ships its code into skills/; the
                    # sandbox broker is its only deployment path, so the install
                    # endpoint refuses it by design (see install_skill).
                    "installable": False,
                    "install_path": "sandbox-broker",
                }
                for row in acquired
            ]
            acquired_names = {row["name"] for row in indexed}
            return [row for row in regular if row["name"] not in acquired_names] + indexed
        finally:
            conn.close()

    def index_acquired_package(self, metadata: dict) -> bool:
        """Index owner-approved metadata without copying code into ``skills/``."""
        required = {
            "name",
            "version",
            "description",
            "author",
            "execution_mode",
            "package_hash",
            "receipt_hash",
            "runtime_image",
            "signature",
        }
        if not isinstance(metadata, dict) or not required.issubset(metadata):
            raise ValueError("complete acquired package metadata required")
        name = str(metadata["name"])
        if metadata.get("execution_mode") != "acquired_sandbox":
            raise ValueError("acquired package must remain sandbox-only")
        self._enforce_skill_contract(
            "publish",
            name,
            source="acquisition",
            review_status=REVIEW_APPROVED,
        )
        signature = json.dumps(
            metadata["signature"],
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        try:
            with self._lock:
                conn.execute(
                    "INSERT OR REPLACE INTO marketplace_acquired_skills "
                    "(name, version, description, author, execution_mode, package_hash, "
                    "receipt_hash, runtime_image, signature_json, indexed_at, review_status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        name,
                        str(metadata["version"]),
                        str(metadata["description"])[:1024],
                        str(metadata["author"])[:128],
                        "acquired_sandbox",
                        str(metadata["package_hash"]),
                        str(metadata["receipt_hash"]),
                        str(metadata["runtime_image"]),
                        signature,
                        datetime.now(timezone.utc).isoformat(),
                        REVIEW_APPROVED,
                    ),
                )
                conn.commit()
        finally:
            conn.close()
        return True

    def remove_acquired_package(self, name: str) -> bool:
        """Remove only the metadata index; package bytes live in the acquired store."""
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        try:
            with self._lock:
                cursor = conn.execute(
                    "DELETE FROM marketplace_acquired_skills WHERE name = ?",
                    (str(name or ""),),
                )
                conn.commit()
                return cursor.rowcount > 0
        finally:
            conn.close()

    def set_review_status(self, skill_name: str, status: str, *,
                          expected_revision: str | None = None) -> bool:
        """Moderate a marketplace skill (H12.12). status ∈ {pending, approved, rejected}."""
        if status not in (REVIEW_PENDING, REVIEW_APPROVED, REVIEW_REJECTED):
            raise ValueError(f"invalid review status: {status}")
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=60)
        try:
            conn.row_factory = sqlite3.Row
            with self._lock:
                conn.execute("BEGIN IMMEDIATE")
                if expected_revision is not None:
                    row = conn.execute(
                        "SELECT rowid, name, version, description, author, agents, requires, "
                        "published_at, review_status, signature FROM marketplace_skills WHERE name = ?",
                        (skill_name,)).fetchone()
                    if row is None:
                        raise ValueError(f"Skill '{skill_name}' not found in registry database.")
                    if self._revision(conn, "marketplace_skills", row)["revision"] != expected_revision:
                        raise StaleMarketplaceRevision("current marketplace revision changed")
                cur = conn.execute(
                    "UPDATE marketplace_skills SET review_status = ? WHERE name = ?",
                    (status, skill_name),
                )
                conn.commit()
            if cur.rowcount == 0:
                raise ValueError(f"Skill '{skill_name}' not found in registry database.")
        finally:
            conn.close()
        # Don't log the caller-supplied name (log-injection); status is a fixed enum.
        logger.info("Marketplace skill review status set to '%s'", status)
        return True

    def approve_skill(self, skill_name: str) -> bool:
        return self.set_review_status(skill_name, REVIEW_APPROVED)

    def reject_skill(self, skill_name: str) -> bool:
        return self.set_review_status(skill_name, REVIEW_REJECTED)

    def install_skill(self, skill_name: str, *, expected_revision: str | None = None,
                      expected_source: str | None = None) -> bool:
        """
        Fetch a dynamic skill package from the database and extract it.

        Moderation gate (H12.12): when JARVIS_REQUIRE_REVIEWED_SKILLS is set, only
        a skill moderated to 'approved' may be installed — an un-reviewed or
        rejected package is refused.
        """
        if expected_revision is not None:
            self._score_ahead(skill_name, expected_revision)
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=60)
        try:
            conn.row_factory = sqlite3.Row
            with self._lock:
                if expected_revision is not None:
                    conn.execute("BEGIN IMMEDIATE")
                acquired = conn.execute(
                    "SELECT 1 FROM marketplace_acquired_skills WHERE name = ?",
                    (skill_name,),
                ).fetchone()
                if acquired is not None:
                    raise BrokerOnlyInstall(
                        "sandbox broker is the only install path for acquired packages"
                    )
                row = conn.execute(
                    "SELECT rowid, name, version, description, author, agents, requires, "
                    "package_zip, published_at, review_status, signature FROM marketplace_skills WHERE name = ?",
                    (skill_name,),
                ).fetchone()
                if not row:
                    raise ValueError(f"Skill '{skill_name}' not found in registry database.")
                zip_data = row["package_zip"]
                status = row["review_status"] or REVIEW_PENDING
                version = row["version"]
                if expected_revision is not None:
                    if self._revision(conn, "marketplace_skills", row)["revision"] != expected_revision:
                        raise StaleMarketplaceRevision("current marketplace revision changed")
                    self._enforce_skill_contract("install", skill_name, review_status=status, version=version)
                    if status != REVIEW_APPROVED:
                        raise PermissionError("skill package must be approved before guarded install")
                    installed = self.install_from_zip(zip_data, expected_name=skill_name,
                                                      expected_source=expected_source)
                    if installed:
                        self._record_history(skill_name, version, "install")
                    return installed
        finally:
            conn.close()

        self._enforce_skill_contract("install", skill_name, review_status=status, version=version)

        if _require_reviewed() and status != REVIEW_APPROVED:
            raise PermissionError(
                f"Skill '{skill_name}' is not approved (review status: {status}). "
                "Moderate it to 'approved' before installing (JARVIS_REQUIRE_REVIEWED_SKILLS)."
            )

        installed = self.install_from_zip(zip_data)
        if installed:
            self._record_history(skill_name, version, "install")
        return installed

    def _score_ahead(self, skill_name: str, expected_revision: str) -> None:
        """H332: score the package before the guarded install takes the registry's lock, so the
        install only looks the report up: a scan can take 20 seconds, and the list of packages
        waits for that lock on the event loop. What is wrong with the package, or with the
        revision, the install itself finds and says."""
        try:
            self.review_package(self.preview_package(skill_name, expected_revision))
        except Exception:
            logger.debug("a marketplace package was not scored ahead of its install", exc_info=True)

    def preview_package(self, skill_name: str, expected_revision: str) -> bytes:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            with self._lock:
                conn.execute("BEGIN")
                if conn.execute("SELECT 1 FROM marketplace_acquired_skills WHERE name = ?",
                                (skill_name,)).fetchone():
                    raise BrokerOnlyInstall("sandbox broker is the only install path for acquired packages")
                row = conn.execute("SELECT rowid, * FROM marketplace_skills WHERE name = ?",
                                   (skill_name,)).fetchone()
                if row is None:
                    raise FileNotFoundError(f"Skill '{skill_name}' not found in registry database.")
                if self._revision(conn, "marketplace_skills", row)["revision"] != expected_revision:
                    raise StaleMarketplaceRevision("current marketplace revision changed")
                return row["package_zip"]
        finally:
            conn.close()

    def _safe_skill_dir(self, raw_name: str, *, action: str = "install") -> Path:
        """Resolve a skill name to a directory strictly inside ``skills_dir``.

        Used for both install (the name an untrusted SKILL.md declares)
        and uninstall so a name with a separator, ``.``/``..``, or a NUL can never
        escape the skills tree. Returns the resolved, in-tree target directory.
        """
        folder = (raw_name or "").lower().replace(" ", "_").strip()
        if not folder or folder in (".", "..") or "/" in folder or "\\" in folder or "\x00" in folder:
            raise ValueError(f"invalid skill name: {raw_name!r}")
        base = self.skills_dir.resolve()
        target = (self.skills_dir / folder).resolve()
        if target == base or base not in target.parents:
            raise ValueError(f"refusing to {action} outside the skills directory: {raw_name!r}")
        return target

    def uninstall_skill(self, skill_name: str, *, purge: bool = False) -> bool:
        """Remove an INSTALLED skill from disk (0.58 Pack Manager).

        Safe by construction: *skill_name* is the on-disk directory name and must
        resolve **strictly inside** ``skills_dir`` — a name with a path separator,
        ``..`` traversal, or a NUL is refused (mirrors the install-time zip-slip
        guard). Returns True when a directory was removed, False when nothing was
        installed under that name.

        The published package is **retained** by default, so ``install_skill`` can
        restore it (the recovery path, since the registry keeps one version). Pass
        ``purge=True`` to also delete the marketplace registry row (full unpublish).
        """
        name = (skill_name or "").strip()
        if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
            raise ValueError(f"invalid skill name: {skill_name!r}")
        base = self.skills_dir.resolve()
        target = (self.skills_dir / name).resolve()
        if target == base or base not in target.parents:
            raise ValueError(f"refusing to remove outside the skills directory: {skill_name!r}")
        self._enforce_skill_contract("uninstall", name, purge=bool(purge), installed=target.exists())

        # Resolve the registry key BEFORE anything is deleted: it comes from the
        # SKILL.md heading inside the directory we are about to remove, and the row is
        # filed under that title rather than the folder name (see `registry_key`).
        key = self.registry_key(name)

        # capture the version before a purge drops the registry row
        version = self._registry_version(key) if self._history is not None else None

        removed = False
        if target.exists() and target.is_dir():
            with mutation_ledger.mutation(target, "uninstall", actor="owner", origin="marketplace", skill=key) as record:
                if record.before is not None:       # else another uninstall was first
                    shutil.rmtree(target)
                    removed = True
        purged = False
        if purge:
            purged = self.remove_from_registry(key)
        if removed and version:
            self._record_history(name, version, "uninstall")
        # log what HAPPENED, not what was asked for: `purge` is the request flag and
        # says nothing about whether a row existed to delete.
        logger.info("Uninstalled a marketplace skill (removed=%s, purge_requested=%s, purged=%s)",
                    removed, purge, purged)
        return removed

    def registry_key(self, skill_name: str) -> str:
        """Map an ON-DISK FOLDER name to the key its registry row is filed under.

        These are not the same string, and assuming they were is a real defect this
        method exists to close. ``publish_skill`` files the row under
        ``manifest.get("name", skill_name)`` — the SKILL.md ``# `` heading — so
        ``skills/weather`` is registered as ``Weather Intel``. Every skill bundled in
        this repo differs that way (a capital or a space), so a lookup by folder name
        matched nothing while reporting success.

        Falls back to the folder name when the manifest is missing or unreadable, which
        is also what ``publish_skill``'s own ``.get(..., skill_name)`` default does.
        """
        name = (skill_name or "").strip()
        if not name:
            return name
        skill_file = self.skills_dir / name / "SKILL.md"
        try:
            if skill_file.exists():
                title = SkillLoader()._parse_manifest(skill_file).get("name")
                if isinstance(title, str) and title.strip():
                    return title.strip()
        except Exception:
            logger.debug("could not read the manifest title for %r; using the folder name", name)
        return name

    def is_registered(self, registry_key: str) -> bool:
        """True when a marketplace_skills row exists under *registry_key*.

        Takes the REGISTRY KEY (a manifest title), not a folder name — pass the result
        of `registry_key()`. Callers use this to observe whether an unpublish actually
        happened instead of reporting the request flag back to the operator.
        """
        return self._registry_version(registry_key) is not None

    def purge_registry_row(self, skill_name: str) -> bool:
        """Unpublish *skill_name* (an on-disk folder) and report what actually happened.

        Resolves the manifest title first, so this deletes the row ``publish_skill``
        really wrote. MUST be called while the skill directory still exists — the title
        lives in its SKILL.md, so after an uninstall there is nothing left to resolve.
        Returns True only when a row was deleted; False is an honest "there was nothing
        published under that name".
        """
        return self.remove_from_registry(self.registry_key(skill_name))

    def remove_from_registry(self, skill_name: str) -> bool:
        """Delete a skill's marketplace registry row (full unpublish). Returns True
        when a row was deleted, False when no such skill was registered."""
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        try:
            with self._lock:
                cur = conn.execute("DELETE FROM marketplace_skills WHERE name = ?", (skill_name,))
                conn.commit()
                return cur.rowcount > 0
        finally:
            conn.close()

    @staticmethod
    def _find_manifest(written: "list[tuple[str, ...]]") -> "tuple[str, ...]":
        """The package's own ``SKILL.md``: the one at its top, which is the one Nerva loads, and
        without it the one in the folder that holds everything else.

        H647: its name, its needs and its signature speak for its own folder only, so a copy
        further down is never taken for it and no file may lie beside its folder. ``skill.md``,
        ``SKILL.md.`` or ``SKILL.md::$DATA`` at the top is that file too on Windows (the first
        also on macOS), so such a name is refused instead of passed over."""
        top = [parts for parts in written
               if len(parts) == 1 and parts[0].split(":")[0].rstrip(". ").casefold() == "skill.md"]
        if any(parts != ("SKILL.md",) for parts in top):
            raise PackageLayout("The file at the top of the package must be named SKILL.md.")
        found = [parts for parts in written if parts[-1] == "SKILL.md"]
        if not found:
            raise PackageLayout("SKILL.md manifest file missing in ZIP package.")
        manifest = min(found, key=len)
        folder = manifest[:-1]
        if any(parts[:len(folder)] != folder for parts in written):
            raise PackageLayout("The package has files outside the folder of its SKILL.md.")
        return manifest

    def _sweep_abandoned_staging(self, *, now: Optional[float] = None) -> None:
        """Remove staging dirs a killed install left in skills_dir; never a live one.

        A SIGKILL between extract and rename leaves ``.nerva-install-*`` behind. The
        loader ignores it (no top-level SKILL.md) but it would hold up to a package's
        worth of disk forever, so it is swept once it is clearly abandoned.
        """
        moment = time.time() if now is None else float(now)
        try:
            candidates = list(self.skills_dir.glob(f"{_STAGING_PREFIX}*"))
        except OSError:
            return
        for path in candidates:
            try:
                if (path.is_dir() and not path.is_symlink()
                        and moment - path.stat().st_mtime > _ABANDONED_STAGING_SECONDS):
                    shutil.rmtree(path)
            except OSError:
                logger.warning("could not sweep an abandoned skill install staging dir")

    def install_from_zip(self, zip_bytes: bytes, *, expected_name: str | None = None,
                         expected_source: str | None = None) -> bool:
        """
        Extract a skill package (zip bytes) into the skills/ directory.

        Hardened (H12.12 → H503): the package is unpacked by the shared
        ``archive_safe.extract_zip_bytes`` — names normalised (``\\`` folded; absolute,
        drive-lettered, ``..`` refused), symlink/device entries RAISE, member-count and
        byte caps (``SKILL_PACKAGE_LIMITS``) — into a private staging dir inside
        skills_dir. The signature gate (JARVIS_REQUIRE_SIGNED_SKILLS) and the
        provenance markers are applied there, and only then is the tree renamed into
        place. H332 — so is the package scan (:mod:`agents.core.skills.package_scan`):
        every staged file is scored first, a dangerous package raises ``PackageRefused``,
        and one that needs the owner's eyes is placed as ``PENDING_REVIEW``, which the
        loader neither runs nor shows to a model until it is approved.
        So a rejected package leaves nothing behind, and a rejected *update*
        no longer deletes the version that was already installed. An accepted
        reinstall replaces the skill directory with exactly the package.
        """
        # Staging lives INSIDE skills_dir so the final placement is a same-volume
        # rename. Its top level never holds a SKILL.md, so discovery ignores it.
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self._sweep_abandoned_staging()
        staging = Path(tempfile.mkdtemp(prefix=_STAGING_PREFIX, dir=self.skills_dir))
        admission = None
        try:
            package = staging / "package"
            # Bytes that are not a readable zip are an ArchiveRejected (a ValueError),
            # so the install-zip route answers 400, not 500.
            from . import install_preview
            manifest_parts, skill_md_bytes, skill_name = install_preview.unpack(zip_bytes, package)
            if expected_name is not None and skill_name != expected_name:
                raise StaleMarketplaceRevision("package name differs from selected marketplace entry")

            # skill_name is still the package's own. Validate the derived folder BEFORE
            # anything is placed, or a name like '..' relocates target_dir outside skills_dir.
            if expected_name is not None:
                try:
                    target_dir = install_preview.target(self, skill_name)
                except ValueError as exc:
                    raise StaleMarketplaceRevision("local skill target changed") from exc
            else:
                target_dir = self._safe_skill_dir(skill_name)
            if target_dir.exists() and not self._holds_skill(target_dir, skill_name):
                # A reinstall replaces its own folder; another skill's is never swapped out.
                raise SkillDocumentInvalid([Problem(
                    "name", f"{skill_name!r} would replace the folder {target_dir.name!r}, which holds "
                            "another skill: uninstall that one first, or rename this one")])
            # Fourth review: asked of every root the loader discovers and of what is loaded,
            # with the package named by the loader's own parse of its SKILL.md.
            registers_as = loader_name(target_dir, skill_md_bytes) or skill_name
            # Fifth review: an update that keeps the name its folder already registers under
            # takes nobody's name, so it is never refused over another holder.
            keeps_name = target_dir.is_dir() and loader_name(target_dir) == registers_as
            holder = None if keeps_name else name_holder(registers_as, except_dir=target_dir,
                                                         extra_roots=[self.skills_dir])
            if holder is not None and not (self.is_registered(skill_name) and self._is_ours(holder)):
                # H349 (third review, B1): the package declares the name of a skill installed
                # from another folder. The loader lets a later folder take a name, so it
                # would take that skill's slot while the owner's folder stays. A name the
                # owner published here, held by a folder of this marketplace's own root, is
                # the registry's own: installing its package beside the folder it was
                # published from is the documented flow. The package then has its own usage
                # row (its install id), so the source's pin and counters are never shown on,
                # or lost to, the package's bytes — whichever folder holds the name.
                raise SkillDocumentInvalid([Problem(
                    "name", f"a skill named {skill_name!r} is already installed from the folder "
                            f"{holder.name!r}: remove or rename that one first, or rename this one")])
            if ((target_dir.exists() or target_dir.is_symlink()) and not self._installed_here(target_dir)
                    and not self.is_registered(skill_name)):
                # H349 (review M2): a same-named skill the marketplace neither installed nor
                # holds a published package of (the owner's own, an agent-made one, an
                # import) is never swapped out for a package. A folder the owner published
                # from is the registry's own skill: installing its package there is the
                # documented restore.
                raise SkillDocumentInvalid([Problem(
                    "name", f"{skill_name!r} would replace the folder {target_dir.name!r}, which holds a skill "
                            "the marketplace did not install or publish: remove or rename that one first")])

            # Signature gate: SKILL.sig lives at the package root (manifest dir). The
            # digest is over relative paths, so verifying the staged tree verifies
            # exactly what will be placed.
            staged_sig_dir = package.joinpath(*manifest_parts[:-1])
            trusted, reason = signing.verify_skill(staged_sig_dir)
            if signing.require_signed() and not trusted:
                raise PermissionError(
                    f"Skill '{skill_name}' rejected: {reason} (JARVIS_REQUIRE_SIGNED_SKILLS)."
                )

            # H332 — scored as unpacked, before this method writes its own markers into it.
            files, odd = package_scan.tree_files(package)
            admission = package_scan.admit(
                files, odd=odd, name=skill_name, source="marketplace", store=self.scans,
                trust=self._package_trust(package, staged_sig_dir, trusted, reason),
                signature=self._signature_line(staged_sig_dir), signature_check=reason)

            # Marketplace content remains external after extraction. A package cannot
            # self-grant the separate owner approval used for in-process execution.
            # Written in staging, so the tree never appears in place without them.
            # H349 (third review, M1): a new install stamps an install id beside the
            # source, so the usage sidecar knows the folder for new whenever the hub first
            # sees it; a reinstall over its own folder keeps the id that folder has.
            existed = target_dir.exists() or target_dir.is_symlink()
            install_id = install_id_of(target_dir) if existed else uuid.uuid4().hex
            marker = "source=marketplace\n" + (f"install={install_id}\n" if install_id else "")
            for provenance_dir in {package, staged_sig_dir}:
                (provenance_dir / OWNER_APPROVED_MARKER).unlink(missing_ok=True)
                (provenance_dir / EXTERNAL_SOURCE_MARKER).write_text(marker, encoding="utf-8")
                if admission.queued:
                    if (provenance_dir / "PENDING_REVIEW").is_dir():
                        raise ValueError("the package uses a reserved name")
                    (provenance_dir / "PENDING_REVIEW").write_text(
                        admission.review_note("marketplace"), encoding="utf-8")

            self.last_created = None
            if expected_source is not None:
                try:
                    source_revision = install_preview.source_revision(target_dir)
                except ValueError as exc:
                    raise StaleMarketplaceRevision("local skill source changed") from exc
                if source_revision != expected_source:
                    raise StaleMarketplaceRevision("local skill source changed")
            with mutation_ledger.mutation(target_dir, "install", actor="owner", origin="marketplace",
                                          skill=registers_as):
                self._place(package, target_dir, staging)
            admission.placed()
            if not existed:
                self.last_created = target_dir
        finally:
            shutil.rmtree(staging, ignore_errors=True)
            if admission is not None:
                admission.close()

        from agents.core.code_guidance import scan_tree

        try:
            self.last_install_warnings = scan_tree(target_dir)
        except Exception:
            logger.warning("code guidance for an installed skill failed", exc_info=True)
            self.last_install_warnings = []
        if self.last_install_warnings:
            logger.warning("Installed skill package has %d code warning(s): %s",
                           len(self.last_install_warnings),
                           ", ".join(sorted({w["rule"] for w in self.last_install_warnings})))

        # Avoid logging the package-derived name/path (log-injection); signature
        # reason is a fixed label.
        logger.info("Installed a marketplace skill package (signature: %s)", reason)
        return True

    def _is_ours(self, folder: Path) -> bool:
        """Whether ``folder`` lies directly in this marketplace's own skills root (where
        ``publish_skill`` reads the folder a package was published from)."""
        try:
            return Path(folder).resolve().parent == self.skills_dir.resolve()
        except OSError:
            return False

    @staticmethod
    def _installed_here(target_dir: Path) -> bool:
        """Whether ``target_dir`` carries the marker a marketplace install writes."""
        marker = target_dir / EXTERNAL_SOURCE_MARKER
        try:
            if target_dir.is_symlink() or marker.is_symlink() or not marker.is_file():
                return False
            return "source=marketplace" in marker.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return False

    @staticmethod
    def _package_trust(package: Path, signed_dir: Path, valid: bool, reason: str) -> str:
        """How far the package scan trusts the sender (H332): only the owner's own key counts
        (an unkeyed digest is one anybody can make), and only when the signature covers the
        whole package, not a folder inside it."""
        return (package_scan.TRUSTED if valid and reason == "signed" and signed_dir == package
                else package_scan.COMMUNITY)

    def review_package(self, zip_bytes: bytes) -> dict:
        """What the package scan says of this package and what an install would do with it
        (H332). Reads only: nothing is placed, and no decision is recorded."""
        from . import install_preview

        with tempfile.TemporaryDirectory(prefix="nerva-scan-") as tmp:
            package = Path(tmp) / "package"
            parts, _, _ = install_preview.unpack(zip_bytes, package)
            signed_dir = package.joinpath(*parts[:-1])
            files, odd = package_scan.tree_files(package)
            return package_scan.review(files, odd=odd, store=self.scans, trust=self._package_trust(
                package, signed_dir, *signing.verify_skill(signed_dir)))

    @staticmethod
    def _signature_line(package_dir: Path) -> str:
        """The package's own SKILL.sig line, for the install record ("" when it has none)."""
        try:
            return (package_dir / signing.SIG_FILENAME).read_bytes()[:200].decode("utf-8", "replace").strip()
        except OSError:
            return ""

    @classmethod
    def _holds_skill(cls, folder: Path, name: str) -> bool:
        """Whether the installed *folder* declares *name* (so an install is a reinstall). An
        earlier version placed a package with a folder around it as it came, where it never
        loaded: such a copy of the marketplace's own is replaced as well."""
        skill_md = folder / "SKILL.md"
        if not skill_md.is_file() and cls._installed_here(folder):
            skill_md = min(folder.rglob("SKILL.md"), key=lambda path: len(path.parts), default=skill_md)
        try:
            installed = declared_name(skill_md.read_bytes())
        except OSError:
            return False
        return installed is not None and installed.casefold() == name.casefold()

    @staticmethod
    def _place(package: Path, target_dir: Path, staging: Path) -> None:
        """Rename the validated *package* to *target_dir*, swapping out any old tree.

        The previous install is moved aside (inside *staging*, removed by the caller)
        only after the new tree is complete, and moved back if the final rename fails.
        """
        previous = None
        if target_dir.exists() or target_dir.is_symlink():
            previous = staging / "previous"
            os.replace(target_dir, previous)
        try:
            os.replace(package, target_dir)
        except BaseException:
            if previous is not None:
                os.replace(previous, target_dir)
            raise
