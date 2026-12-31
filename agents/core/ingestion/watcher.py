"""
watcher.py — Continuous Ingestion Watcher for Howard's Digital Twin.

Monitors the runtime data root's ``ingestion/`` Facebook and WhatsApp export
directories recursively (or an explicitly injected source root).
If any new or modified conversation files are found, or the owner's names in exports
(memory.export_owner_names) changed since the last run, it triggers the IngestionPipeline
to automatically ingest the new chat history, update stylometry/knowledge,
and rebuild cached embeddings.
"""

import json
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Optional

from agents.core.persistence import atomic_write_json

from .lifecycle import default_archive_root, default_import_root
from .pipeline import ArchiveChanged, IngestionPipeline, read_last_summary
from .provenance import default_ledger_if_enabled

logger = logging.getLogger("jarvis.ingestion.watcher")


class IngestionWatcher:
    """Recursively monitors data directories for exports and triggers ingestion."""

    def __init__(
        self,
        data_root: str | Path | None = None,
        state_path: str | Path | None = None,
        pipeline: Optional[IngestionPipeline] = None,
        hold: Optional[Callable[["IngestionWatcher", dict, int], bool]] = None,
    ):
        #: H424: asked before an import; True means the owner decides first.
        self._hold = hold
        #: One import at a time: the regular check and an approved one share the pipeline.
        self._running = threading.Lock()
        self.data_root = Path(data_root) if data_root is not None else default_import_root()
        self.state_path = (
            Path(state_path)
            if state_path is not None
            else default_archive_root() / "watcher_state.json"
        )
        # 0.37 (opt-in): attach a provenance ledger when JARVIS_PROVENANCE is set so
        # each watcher-triggered run stamps an auditable origin record; else None →
        # ingestion byte-identical (no conversation ids written at rest).
        self.pipeline = pipeline or IngestionPipeline(
            data_root=self.data_root, ledger=default_ledger_if_enabled())
        self.state_path.parent.mkdir(parents=True, exist_ok=True)

    def _get_current_files(self) -> dict[str, float]:
        """Scan data directories recursively for JSON and TXT files.

        Returns a dictionary mapping relative file paths to their modification times.
        """
        current = {}
        if not self.data_root.exists():
            return current

        # Search for Facebook messages (*.json) and WhatsApp exports (*.txt)
        for ext in ("**/*.json", "**/*.txt"):
            for path in self.data_root.glob(ext):
                if path.is_file():
                    try:
                        rel = path.relative_to(self.data_root).as_posix()
                        current[rel] = path.stat().st_mtime
                    except Exception as e:
                        logger.warning(f"Failed to stat {path}: {e}")
        return current

    def _owner_names_changed(self) -> bool:
        """Whether the owner's names differ from those the archive was built with."""
        try:
            names = self.pipeline.owner_names()
        except Exception as e:
            logger.warning(f"Ingestion Watcher: the owner's names cannot be read: {e}")
            return False
        used = (read_last_summary(self.pipeline.output_root) or {}).get("owner_names")
        # An archive from before the names were a setting is read again once there is one.
        return bool(names) if used is None else list(names) != used

    def _load_state(self) -> dict[str, float]:
        """Load the last seen file states from disk."""
        if not self.state_path.exists():
            return {}
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"Failed to read watcher state: {e}")
            return {}

    def _save_state(self, state: dict[str, float]) -> None:
        """Save the current file states to disk."""
        try:
            atomic_write_json(self.state_path, state)
        except Exception as e:
            logger.warning(f"Failed to write watcher state: {e}")

    def check_and_run(self) -> bool:
        """Check for folder updates; run ingestion pipeline if changes are found.

        Returns True if pipeline ran successfully, False otherwise (nothing new, the import
        waits for the owner, or it failed).
        """
        if not self._running.acquire(blocking=False):
            return False                 # an approved import is running; look again next time
        try:
            return self._check_and_run()
        finally:
            self._running.release()

    def import_reviewed(self, snapshot: str, digest: str) -> bool:
        """Import what the owner approved, if the exports are still what was reviewed
        (*snapshot* of the files and the owner's names, *digest* of their messages). Whether it was imported; a
        run that fails part-way raises. Blocking."""
        from agents.core.learning.direct_memory import files_key

        with self._running:
            current = self._get_current_files()
            if files_key(current, self.pipeline.owner_names()) != snapshot:
                return False
            try:
                self.pipeline.run(expected=digest)
            except ArchiveChanged:
                return False
            self._save_state(current)
            return True

    def _check_and_run(self) -> bool:
        if not self.data_root.exists():
            # Dynamically create the folder structures if they do not exist
            self.data_root.mkdir(parents=True, exist_ok=True)
            (self.data_root / "facebook" / "messages" / "inbox").mkdir(parents=True, exist_ok=True)
            (self.data_root / "whatsapp").mkdir(parents=True, exist_ok=True)
            logger.info("Ingestion folder structures created dynamically")

        current = self._get_current_files()
        previous = self._load_state()

        # Check for additions or modification changes
        changes = []
        for file, mtime in current.items():
            if file not in previous:
                changes.append(f"new: {file}")
            elif previous[file] != mtime:
                changes.append(f"modified: {file}")

        # Check for deletions
        for file in previous:
            if file not in current:
                changes.append(f"deleted: {file}")

        # The same files read under other names mark other messages as the owner's.
        if current and self._owner_names_changed():
            changes.append("the owner's names in exports")

        if not changes:
            logger.debug("Ingestion Watcher: no changes detected.")
            return False

        if self._hold is not None:
            try:
                waits = self._hold(self, current, sum(1 for file in previous if file not in current))
            except Exception as e:
                logger.warning(f"Ingestion Watcher: could not ask for approval, nothing imported: {e}")
                waits = True
            if waits:
                return False

        logger.info(f"Ingestion Watcher: changes detected! ({len(changes)} files). Running pipeline...")
        logger.info(f"Changes: {', '.join(changes[:5])}" + ("..." if len(changes) > 5 else ""))

        try:
            # Re-run pipeline to fully consolidate SQLite / Embeddings cache
            self.pipeline.run()
            # Update disk state to avoid double-runs
            self._save_state(current)
            logger.info("Ingestion Watcher: pipeline ran and state updated successfully.")
            return True
        except Exception as e:
            logger.error(f"Ingestion Watcher: pipeline run failed: {e}")
            return False
