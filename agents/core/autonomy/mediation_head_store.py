"""Durable latest-head store behind ``MonotonicHeadAnchor`` (B7 / DRA-59).

``agents.core.autonomy.mediation`` deliberately owns no policy, no key and no
storage: it only defines the fail-closed adapter (``MonotonicHeadAnchor``) for a
trusted monotonic latest-head CAS store held *outside* the rollbackable queue
database. This module is that store.

Why a separate file and not a row in ``autonomy.db``: the whole point of the
anchor is that restoring an older SQLite snapshot must not restore execution
authority. A head kept inside the same database rolls back with it. The file
lives under ``<data root>/security/`` beside the transparency log
(``agents/core/security/anchor.py``), following the same convention of a local
append-only/authoritative file standing in for an external service.

Honest limits: this defends against whole-file and signed-prefix rollback of the
queue database, which is the threat the B7 design names. It does *not* defend
against an attacker who can rewrite the entire runtime data directory — that
needs a genuinely external transparency service, which remains future work.

Every failure path is closed: a missing, unreadable, malformed or
schema-invalid head reads as ``None`` (the anchor treats that as unavailable),
and every compare-and-swap failure returns ``False`` rather than raising.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from agents.core.autonomy.mediation import (
    SCHEMA_VERSION,
    MediationHead,
    MonotonicHeadAnchor,
)
from agents.core.paths import data_path

logger = logging.getLogger("jarvis.autonomy.mediation")

MEDIATION_MODES = frozenset({"off", "hold", "enforce"})
_ENV_VAR = "JARVIS_TASK_MEDIATION"


def _lock(handle) -> None:
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        return
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _unlock(handle) -> None:
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows
        import msvcrt
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return
    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class FileMediationHeadStore:
    """A single-file, lock-guarded, monotonic latest-head CAS store."""

    def __init__(self, path: str | Path | None = None) -> None:
        # Resolved now, not at import: data_path() honors the current
        # JARVIS_HOME, and binding it at import time leaks the live store into
        # temp-home runs (the memory_logs lesson in memory/persistence.py).
        self.path = Path(path) if path is not None else data_path(
            "security", "task_mediation_head.json"
        )
        self._lock_path = self.path.with_name(self.path.name + ".lock")

    # ── read ──────────────────────────────────────────────────────────────

    def load(self) -> MediationHead:
        """The stored head; raises ``FileNotFoundError`` when there is none and another
        error when the file is not a head. For a caller that says which of the two it is."""
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        # MediationHead.__post_init__ re-validates version, sequence, count
        # and digest shape, so a hand-edited file fails here, not later.
        return MediationHead(
            version=raw["version"],
            last_sequence=raw["last_sequence"],
            last_event_hash=raw["last_event_hash"],
            event_count=raw["event_count"],
            signature=raw["signature"],
        )

    def read(self) -> MediationHead | None:
        """The stored head, or ``None`` when it is absent or not trustworthy."""
        try:
            return self.load()
        except FileNotFoundError:
            return None
        except Exception:
            logger.warning("mediation head is unreadable; treating as unavailable",
                           exc_info=True)
            return None

    def accessible(self) -> bool:
        """Whether this account can read the head and store a new one, judged without writing.
        ``compare_and_swap`` needs the lock file beside it and a new file in the folder."""
        if os.path.isdir(self.path) or os.path.isdir(self._lock_path):
            return False
        for path, need in ((self.path, os.R_OK), (self._lock_path, os.R_OK | os.W_OK)):
            if os.path.exists(path) and not os.access(path, need):
                return False
        folders = (self.path.parent, *self.path.parent.parents)
        nearest = next((folder for folder in folders if os.path.exists(folder)), None)
        return nearest is not None and os.path.isdir(nearest) and os.access(nearest, os.W_OK | os.X_OK)

    # ── compare-and-swap ──────────────────────────────────────────────────

    def compare_and_swap(
        self, expected: MediationHead | None, replacement: MediationHead
    ) -> bool:
        """Advance the head only from ``expected``, and only forwards."""
        if not isinstance(replacement, MediationHead):
            return False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._lock_path, "a+b") as handle:
                _lock(handle)
                try:
                    current = self.read()
                    if current != expected:
                        return False
                    if replacement.version != SCHEMA_VERSION:
                        return False
                    if current is None:
                        # Bootstrap is only ever from an empty chain.
                        if replacement.last_sequence != 0:
                            return False
                    elif replacement.last_sequence <= current.last_sequence:
                        return False
                    self._write_locked(replacement)
                    return True
                finally:
                    _unlock(handle)
        except Exception:
            logger.warning("mediation head compare-and-swap failed", exc_info=True)
            return False

    def _write_locked(self, head: MediationHead) -> None:
        """Durably replace the head file (fsync file, replace, fsync dir).

        The queue commits its SQLite transaction *after* the anchor advances, so
        the head must already be on stable storage when that commit lands.
        """
        directory = self.path.parent
        fd, tmp = tempfile.mkstemp(dir=str(directory), prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(asdict(head), handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
            tmp = None
            try:
                dir_fd = os.open(str(directory), os.O_RDONLY)
            except OSError:  # pragma: no cover - Windows has no directory fds
                return
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        finally:
            if tmp is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)


def make_task_mediation_anchor(path: str | Path | None = None) -> MonotonicHeadAnchor:
    """The production anchor: a `FileMediationHeadStore` held by closure."""
    store = FileMediationHeadStore(path)
    return MonotonicHeadAnchor(store.read, store.compare_and_swap)


MALFORMED_MODE_MESSAGE = (
    f"Refusing to start: unparseable value for {_ENV_VAR}.\n"
    "Use one of off|hold|enforce. An unrecognized spelling has nowhere safe to fall "
    "back to: 'off' is this flag's UNPROTECTED position, so a typo would silently "
    "disable every B7 task-mediation tamper-evidence protection. Refusing to start "
    "instead (same convention as boot_guards.assert_parseable_posture_flags)."
)


def task_mediation_mode_is_malformed() -> bool:
    """True when ``JARVIS_TASK_MEDIATION`` is SET to a value no mode recognizes.

    The enum counterpart of ``env_config.env_flag_is_malformed``: unset, empty and
    whitespace-only are the documented "use the declared default" state, not a
    mistake. Callers get the variable name, never the value.
    """
    raw = os.environ.get(_ENV_VAR)
    return raw is not None and raw.strip() != "" and raw.strip().lower() not in MEDIATION_MODES


def resolve_task_mediation_mode() -> str:
    """``JARVIS_TASK_MEDIATION`` as a mode TaskQueue accepts — default ``off``.

    Unset (or empty/whitespace) keeps the shipped-dark default ``off``. A value
    that is set but spells no known mode raises ``SystemExit`` rather than
    resolving: unlike an AUD-14 boolean, whose default is the safe position, this
    flag's default *is* the unprotected one, so the ``env_config`` "junk → declared
    default" rule would fail open. ``boot_guards.assert_parseable_posture_flags``
    raises the same refusal earlier, before anything is constructed; this is the
    backstop for every other entry into the orchestrator. ``SystemExit`` (a
    BaseException) is deliberate — a boot path's ``except Exception`` must not
    swallow the refusal and leave the queue unmediated.
    """
    raw = os.environ.get(_ENV_VAR, "")
    mode = str(raw).strip().lower()
    if not mode:
        return "off"
    if mode in MEDIATION_MODES:
        return mode
    logger.error("%s is not one of off|hold|enforce; refusing to start", _ENV_VAR)
    raise SystemExit(MALFORMED_MODE_MESSAGE)


def refusal_warning(mode: str, *, kernel_on: bool) -> str | None:
    """What to say when the hub starts in *mode* and the Action Kernel is off; None when that
    pair refuses nothing. The kernel decides every signed admission, so without it ``enforce``
    admits no classified task; ``hold`` admits none by design, and stays that way in ``enforce``."""
    if kernel_on or mode not in {"enforce", "hold"}:
        return None
    refused = ("the hub refuses every new task that needs a signed record: approval cards, tasks "
               "from scheduled jobs and the hub's own alerts")
    if mode == "enforce":
        text = (f"{_ENV_VAR}=enforce, but the Action Kernel is off, so {refused}. Set "
                f"JARVIS_ACTION_KERNEL=1 and restart the hub, or set {_ENV_VAR}=off.")
    else:
        text = (f"{_ENV_VAR}=hold, so {refused}. The Action Kernel is off too: changing to enforce "
                "would still refuse them until you set JARVIS_ACTION_KERNEL=1.")
    return text + " `nerva doctor` (row task_mediation) lists everything enforce needs."


def warn_if_starting_mode_refuses(mode: str) -> None:
    """Log :func:`refusal_warning` as the hub starts: the refusals themselves come later, one
    request at a time, and name a missing decision instead of the switch."""
    from agents.core.kernel import kernel_enabled

    warning = refusal_warning(mode, kernel_on=kernel_enabled())
    if warning:
        logger.warning("%s", warning)
