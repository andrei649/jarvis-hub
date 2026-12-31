"""hub_update_apply.py — apply an update to the running hub, verify it, roll it back (H624).

G21 (:mod:`agents.core.hub_update`) built the read-only half: what the hub runs, how far
behind its upstream it is, a fetch, a restart. Applying was refused because nothing could
tell whether the new commit is one the owner trusts. This module adds that check and the
pipeline behind it.

**Trust** (:func:`trust_status`, :func:`request_trust`). The owner pins trust once, through
an approval card at the irreversible tier (``hub.update_trust``), in one of three modes:

* ``ssh`` — allowed SSH signing keys. Nerva writes its own allowed-signers file under
  ``<data root>/update/`` and verifies with ``gpg.ssh.allowedSignersFile`` pointing at it;
  a commit (or a tag that points at it) is accepted only when git reports a good signature
  by one of those exact key fingerprints.
* ``gpg`` — OpenPGP public keys, imported into a dedicated keyring (``GNUPGHOME`` under
  ``<data root>/update/gnupg``, nothing else in it, key fetching off); the fingerprints the
  owner declared must be exactly the primary keys in the block.
* ``pinned`` — one exact commit the owner chose; only that commit can be applied.

With no trust configured every apply is refused, named. Verification runs git with a fixed
argv, the minimal environment of G21 (``hub_update._git_env``), hooks and fsmonitor off, the
``ext::`` transport refused, the global and system git configuration ignored, and the signing
programs fixed (``ssh-keygen`` / ``gpg``; the other formats point at a program that does not
exist), so a repository can never choose what runs during verification. Nothing from the
working tree is executed to verify it.

**Channel** (:func:`tracked`, :func:`request_channel`, H173). Updates come from the branch the
checkout follows (``@{u}``) until the owner names another one of a remote the checkout knows,
through a card of its own (``hub.update_channel``). The choice is ``<data root>/update/channel.json``:
outside the code, so an update, a rollback and a restore of older data keep it. It says where to
look, never what is trusted, and nothing switches or resets the checkout: a branch that does not
contain the running commit offers no update.

**Apply** (:func:`plan`, :func:`request_apply`, :func:`apply_approved`). ``plan`` says what
would change: the commits, the files, whether the pinned dependency lock changed (and whether
:func:`lock_problem` refuses it), files that may carry a schema migration
(:func:`_possible_migrations`: a migration-shaped name, or store code by content — the stores
declare their migrations inline; a scan that cannot run assumes one), the version from → to,
the trust verdict and every refusal.
``request_apply`` queues a ``hub.update`` card showing that plan and the exact target commit.
Only a person's plain accept of the unchanged card runs the pipeline, as an ops action whose
log the HUD follows live (``GET /api/admin/ops/actions/stream``) and which is copied into the receipt:

1. re-check: HEAD is still the plan's ``from``, the target still verifies, the tree is clean
   (or the owner chose ``stash``: the changes are stashed, never discarded);
2. a fresh full backup of the data root, created and verified immediately before;
3. a receipt (``<data root>/update/current.json`` + ``receipts.jsonl``): from, to, backup,
   who approved, when;
4. HEAD and the tree re-read (the backup took time), then ``git merge --ff-only <target sha>``
   — never a merge commit, never a ref that could move;
5. when the dependency lock changed: ``pip install --require-hashes --only-binary :all:
   --no-deps -r requirements-beta.lock`` (hash-pinned, wheels only, so no build script runs);
6. the hub restarts through ``hub_restart``; schema migrations run as each store opens in
   the restarted hub (the H23.7 framework), which is why the backup comes first.

**Verify after restart** (:func:`on_boot`, :func:`verify_after_restart`). The restarted hub
polls its own ``/readyz`` on loopback and checks that it booted from the target commit and
reports the target's version. On success the receipt says ``verified``. On failure — or
when the new code cannot even start: ``serve.py`` counts the boots (:func:`boot_guard`) —
the update is rolled back: git back to ``from`` (``git reset --keep``, which never discards
uncommitted changes), the old lock reinstalled when it had changed and the packages the new
lock added removed, the pre-update backup staged for an in-place restore when a migration may
have run (the restore keeps the live ``update/`` state: trust and receipts), and the hub
restarted again. While the emergency stop or a kill-switch halt is engaged the update, the
rollback and the restart are held; a rollback that already moved the checkout finishes but does
not restart (H084; :func:`rollback_offline`, run by a person at the machine, is not held). A rollback whose reinstall failed or whose backup could not be staged ends
``rollback_incomplete`` with the command to run, never ``rolled_back``. The probe opens
loopback with no proxy. What the automatic rollback cannot do is :data:`AUTO_ROLLBACK_LIMITS`.

**Rollback** (:func:`request_rollback`): the last update, as a ``hub.update_rollback`` card
(the same steps), and :func:`rollback_offline` for a hub that is not running.

**One at a time** (:func:`checkout_lock`, H013). An update, a rollback and a repair hold an OS file
lock on the checkout, ``nerva-update.lock`` in its git folder, before they back anything up: the hub
of another profile, or a command at the computer, runs the same files and is refused with the
process that holds it. The system frees it when that process ends. The offline commands also hold
``hub.lock``, so no hub starts on this data while files and packages move (:func:`alone`). What
``serve.py`` and ``scripts/update_repair.py`` do with the standard library alone, when this module
does not load, does not take the lock; they go by the processes the record names.

**What the restart did** (:func:`_note_restart`, :func:`_note_started`, H013). The receipt keeps
which process asked for the restart, which one started in its place (a restart on POSIX keeps the
process number, so each start has an id of its own), under which service manager, and when it
answered ready.

Every request, apply, verification and rollback is audited (the intent log, and the hub log).
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import importlib
import importlib.metadata
import json
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess  # nosec B404 - fixed argv, no shell
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from typing import Any

from agents.core import exec_cache, hub_update
from scripts import update_repair
from scripts.venv_ownership import preflight_venv

logger = logging.getLogger("jarvis.hub_update_apply")

APPROVAL_KIND = "hub.update"
ROLLBACK_KIND = "hub.update_rollback"
TRUST_KIND = "hub.update_trust"
CHANNEL_KIND = "hub.update_channel"
KINDS = (APPROVAL_KIND, ROLLBACK_KIND, TRUST_KIND, CHANNEL_KIND)
#: The HUD as it is served. It travels with the code; its source is in ``frontend/``.
HUD_BUNDLES = ("agents/web/v2/", "agents/web/workspace/")
#: How long a request for another channel looks for a branch the checkout has not seen.
CHANNEL_FETCH_S = 25
TRUST_MODES = ("ssh", "gpg", "pinned")
DIRTY_POLICIES = ("refuse", "stash")
#: The lock the installer uses (scripts/bootstrap.py LOCK_FILE); the only one an update installs.
DEPENDENCY_LOCK = "requirements-beta.lock"
#: A program that does not exist: the signature formats a trust mode does not use point here.
_NO_PROGRAM = "/nonexistent/nerva-signing-disabled"
_HEX_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_REF = re.compile(r"^(?!-)(?!.*\.\.)(?!.*@\{)(?!.*//)[A-Za-z0-9._/-]{1,200}$")
_PRINCIPAL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,63}$")
_SSH_KEY = re.compile(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com|"
                      r"sk-ecdsa-sha2-nistp256@openssh\.com) ([A-Za-z0-9+/]+={0,3})(?: [^\r\n]{0,200})?$")
_GPG_FPR = re.compile(r"^[0-9A-F]{40}(?:[0-9A-F]{24})?$")
_SSH_FPR = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
_VERSION = re.compile(r"""^__version__\s*=\s*["']([^"'\s]{1,40})["']""", re.M)
#: Changed paths that may carry a schema migration (the stores migrate when they open).
_MIGRATION = re.compile(r"(^|/)(migrations?|persistence)(/|\.py$)|(^|/)(db|schema|store)\.py$|migrat", re.I)
#: Contents that mark a changed file as store code that may migrate data when it opens: DDL,
#: SQLite's schema version, a schema-version constant or migration list, an SQLite connect.
#: POSIX ERE for ``git grep -E -i`` (run against the commit, never the working tree).
_STORE_CODE = (r"alter[[:space:]]+table|create[[:space:]]+(temp(orary)?[[:space:]]+)?(virtual[[:space:]]+)?table|"
               r"create[[:space:]]+(unique[[:space:]]+)?index|user_version|schema_?version|_?migrations?[[:space:]]*[=:(]|"
               r"apply_migrations|sqlite3?\.connect|executescript")
_LOCK_REQ = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[A-Za-z0-9._,-]+\])?==[A-Za-z0-9._+!-]+")
_LOCK_HASH = re.compile(r"^--hash=sha(256|384|512):[0-9a-f]{64,128}$")
#: What the automatic rollback cannot do (status, the apply card, docs/UPGRADE.md).
AUTO_ROLLBACK_LIMITS = (
    "the automatic rollback runs in the code it rolls back from: a release whose serve.py, or whose "
    "agents/core/hub_update_apply.py and its imports, break before the boot guard runs cannot roll "
    "itself back through this module. serve.py then still counts the boots with the standard library "
    "and, past JARVIS_UPDATE_MAX_BOOTS, moves the checkout back with plain git (no data restore, no "
    "dependency reinstall); when even serve.py does not run, stop Nerva and run "
    "`nerva update rollback --offline --yes` (or, if that does not import either, `git reset --keep "
    "<from>` in the checkout and reinstall requirements-beta.lock)")
MAX_KEYS = 8
MAX_ARMOR_BYTES = 64_000
MAX_COMMITS = 200
MAX_FILES = 500
VERIFY_POLL_S = 2.0
PIP_TIMEOUT_S = 900
GPG_TIMEOUT_S = 30

_STATE_LOCK = threading.RLock()
#: This process as a start of Nerva. ``id`` is new in every process image, also after a restart
#: that keeps the process number.
_BOOT: dict[str, Any] = {"commit": None, "id": uuid.uuid4().hex[:12], "started_at": None}


#: The refusals that are about how this copy was installed: their detail is a sentence with the way that works.
NOT_BY_ITSELF = ("container", "not_a_git_checkout")


class UpdateRefused(Exception):
    """A request refused before anything was queued or changed: ``code`` names it."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail


# ── where the state lives ──────────────────────────────────────────────────────

def state_dir() -> Path:
    from agents.core.paths import data_root

    return data_root() / "update"


def _read_json(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}")
    tmp.write_text(json.dumps(value, indent=2, sort_keys=True, default=str), encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 19:
                with suppress(OSError):
                    tmp.unlink()
                raise
            time.sleep(0.005)


def _append_receipt(record: dict) -> None:
    path = state_dir() / "receipts.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True, default=str) + "\n")


def receipts(limit: int = 50) -> list[dict]:
    """The receipts, newest last (each line is one state an update or rollback reached)."""
    path = state_dir() / "receipts.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-max(1, limit):]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def current() -> dict | None:
    """The update or rollback in flight (it survives the restart), or None."""
    return _read_json(state_dir() / "current.json")


def _save_current(record: dict) -> None:
    _write_json(state_dir() / "current.json", record)


def _close_current(record: dict, result: str, **extra: Any) -> dict:
    """Write the terminal state: the receipt line, then no update in flight. A record that was
    refused because another one is in flight (or held, H084) leaves that one's state alone."""
    record.update(extra)
    record["result"] = result
    record["ended_at"] = time.time()
    _phase(record, result)
    good = result == ("rolled_back" if record.get("kind") == "rollback" else "verified")
    why = record.get("rollback_problem") or record.get("reason")
    if why and not good:   # H160: a log ends with why the action did not go through
        _logger_for(record)(f"{record.get('kind')} {result.replace('_', ' ')}: "
                            f"{STOP_WORDS.get(why) or str(why).replace('_', ' ')}")
    _append_receipt(record)
    hub_update.settle(record.get("action_id"), result, good)
    in_flight = current()
    if in_flight is None or in_flight.get("id") == record.get("id"):
        (state_dir() / "current.json").unlink(missing_ok=True)
    return record


def _phase(record: dict, phase: str) -> None:
    record["phase"] = phase
    record.setdefault("phases", []).append({"phase": phase, "at": time.time()})
    hub_update.note_phase(record.get("action_id"), phase)


# ── one update of the checkout at a time ────────────────────────────────────────

LOCK_NAME = "nerva-update.lock"
#: A look at the lock (:func:`lock_status`) takes it for a moment: a real taker tries again.
_LOCK_TRIES, _LOCK_PAUSE = 5, 0.05
_LOCK_GUARD = threading.Lock()
#: The lock while this process holds it, and which thread does (it may take it again).
_LOCK: dict[str, Any] = {"handle": None, "thread": None, "depth": 0, "note": None}


def lock_path() -> Path:
    """Beside git's own state: what the lock protects is the checkout, whose code the hub of every
    profile runs, and not one data folder."""
    folder = hub_update._git_dir()
    return (folder if folder is not None else state_dir()) / LOCK_NAME


def _lock_note(kind: str, receipt_id: str | None) -> dict:
    from agents.core.paths import data_root

    return {"pid": os.getpid(), "kind": kind, "receipt": receipt_id, "since": time.time(), "home": str(data_root())}


def _write_lock_note(handle: Any, note: dict) -> None:
    with suppress(OSError):              # who holds it is for people; the lock is the system's
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps(note))
        handle.flush()


def _read_lock_note(handle: Any) -> dict:
    try:
        handle.seek(0)
        note = json.loads(handle.read(4096))
    except (OSError, ValueError):
        return {}
    return note if isinstance(note, dict) else {}


def _lock_words(note: dict) -> str:
    since = note.get("since")
    # UTC and said so, not the owner's clock: these words are written while packages may be half installed, and
    # the owner's zone is a setting, whose module needs them.
    when = time.strftime(" since %Y-%m-%d %H:%M:%S UTC", time.gmtime(since)) if type(since) in (int, float) else ""
    what = {"rollback": "rolling back", "repair": "repairing"}.get(str(note.get("kind")), "updating")
    return f"process {note.get('pid') or 'unknown'} is {what} this install{when}"


def _left_behind(note: dict) -> dict | None:
    """The update the hub of another data folder left on this checkout, from the last note in the
    lock: its process is gone, or waits for a restart, and only that hub (or a repair for it) can
    end it. The note keeps it while others hold the lock."""
    from agents.core.paths import data_root

    for left in (note, note.get("left")):
        if not isinstance(left, dict):
            continue
        home, receipt_id = left.get("home"), left.get("receipt")
        if isinstance(home, str) and home and receipt_id and home != str(data_root()):
            record = _read_json(Path(home) / "update" / "current.json")
            if record is not None and record.get("id") == receipt_id:
                return {"home": home, "receipt": receipt_id, "cut_off": cut_off(record)}
    return None


def _refuse_on_top() -> None:
    """New work, with the lock in hand: not on a checkout whose last update has not ended. Putting
    an own record right is no new work, and needs no other hub."""
    if left := (_LOCK["note"] or {}).get("left"):
        raise UpdateRefused("update_in_progress", _left_words(left))


def _left_words(left: dict) -> str:
    # a repair ends what was cut off; what waits for a start, only that start can end
    return (f"the update of the Nerva on {left['home']} has not ended: start that Nerva"
            + (", or run `nerva update repair` for it" if left.get("cut_off") else " and let it check its version"))


@contextmanager
def checkout_lock(kind: str, receipt_id: str | None = None) -> Iterator[None]:
    """Hold the checkout for one update, rollback or repair; ``update_in_progress`` with the
    process that holds it when another one does. The thread that holds it may take it again."""
    from agents.core import install_identity

    me = threading.get_ident()
    with _LOCK_GUARD:
        if _LOCK["handle"] is not None:
            if _LOCK["thread"] != me:
                raise UpdateRefused("update_in_progress", _lock_words(_LOCK["note"] or {}))
            _LOCK["depth"] += 1
            if receipt_id:
                _LOCK["note"] = {**_LOCK["note"], "kind": kind, "receipt": receipt_id}
                _write_lock_note(_LOCK["handle"], _LOCK["note"])
        else:
            path = lock_path()
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                handle = install_identity._open_hub_lock(path)
            except OSError as exc:
                raise UpdateRefused("update_lock_unavailable", f"{path}: {type(exc).__name__}") from None
            try:
                _lock_or_refuse(handle)
            except BaseException:
                handle.close()
                raise
            note = {**_lock_note(kind, receipt_id), "left": _left_behind(_read_lock_note(handle))}
            _write_lock_note(handle, note)
            _LOCK.update(handle=handle, thread=me, depth=1, note=note)
    try:
        yield
    finally:
        with _LOCK_GUARD:
            _LOCK["depth"] -= 1
            if _LOCK["depth"] == 0:
                handle = _LOCK["handle"]
                _LOCK.update(handle=None, thread=None, note=None)
                try:
                    install_identity._file_unlock(handle)
                finally:
                    handle.close()


def _lock_or_refuse(handle: Any) -> None:
    from agents.core import install_identity

    for left in reversed(range(_LOCK_TRIES)):
        try:
            install_identity._file_lock(handle, blocking=False)
            return
        except (BlockingIOError, PermissionError):         # held (POSIX, Windows)
            if not left:
                raise UpdateRefused("update_in_progress", _lock_words(_read_lock_note(handle))) from None
            time.sleep(_LOCK_PAUSE)
        except OSError as exc:                             # a file system that cannot lock
            raise UpdateRefused("update_lock_unavailable", f"{lock_path()}: {type(exc).__name__}") from None


def lock_status() -> dict:
    """Who works on the checkout right now: ``{"held", "here", "pid", "kind", "receipt", "since",
    "home", "says", "left"}``; ``left`` is what the hub of another data folder left unfinished on it.
    A look: nothing is created, and what cannot be read counts as free."""
    from agents.core import install_identity

    free = {"held": False, "here": False, "says": None, "left": None}

    def left_by(note: dict) -> str | None:
        left = _left_behind(note)
        return _left_words(left) if left else None

    with _LOCK_GUARD:                    # and one look at a time, so that two do not take each other for a holder
        if _LOCK["handle"] is not None:
            return {**_LOCK["note"], "held": True, "here": True, "says": _lock_words(_LOCK["note"]),
                    "left": left_by(_LOCK["note"])}
        try:
            handle = lock_path().open("r", encoding="ascii")
        except OSError:
            return free
        with handle:
            for left in reversed(range(_LOCK_TRIES)):
                try:
                    install_identity._file_lock(handle, blocking=False)
                except (BlockingIOError, PermissionError):
                    if left:
                        time.sleep(_LOCK_PAUSE)
                        continue
                    note = _read_lock_note(handle)
                    keep = {k: note.get(k) for k in ("pid", "kind", "receipt", "since", "home")}
                    return {"held": True, "here": False, **keep, "says": _lock_words(note), "left": None}
                except OSError:
                    return free
                note = _read_lock_note(handle)
                install_identity._file_unlock(handle)
                return {**free, "left": left_by(note)}
    return free


def _kept_from(seen: dict | None = None) -> str | None:
    """What keeps a new update or rollback off the checkout, in words, or None."""
    seen = lock_status() if seen is None else seen
    return _busy(seen) or seen["left"]


def _busy(seen: dict | None = None) -> str | None:
    """Who else works on the checkout right now, in words, or None. Work of this thread is not
    someone else's: an offline update holds the lock while it plans."""
    seen = lock_status() if seen is None else seen
    mine = seen["here"] and _LOCK["thread"] == threading.get_ident()
    return seen["says"] if seen["held"] and not mine else None


@contextmanager
def alone(kind: str, say: Callable[[str], None] | None = None) -> Iterator[None]:
    """For a person at the computer: no hub runs this code, none starts on this data while the
    work goes on, and no other update or repair works on the checkout."""
    from agents.core import install_identity, paths

    root = paths.install_root()
    profiles = paths.profiles_root(root)
    homes = [root, *(sorted(profiles.iterdir()) if profiles.is_dir() else ())]
    mine = paths.data_root()
    for home in homes:
        if home != mine and install_identity.hub_lock_taken(home):
            raise UpdateRefused("hub_running", f"Nerva runs on {home}: stop it first")
    had = install_identity.holds_hub_lock()
    try:
        install_identity.acquire_hub_lock()
    except install_identity.HubAlreadyRunning as exc:
        raise UpdateRefused("hub_running", f"Nerva runs on this data ({exc}): stop it first") from None
    try:
        with checkout_lock(kind):
            _SAY["to"] = say
            try:
                yield
            finally:
                _SAY["to"] = None
    finally:
        if not had:
            install_identity.release_hub_lock()


# ── what the restart did ───────────────────────────────────────────────────────

def _this_start() -> dict:
    return {"pid": os.getpid(), "start": _BOOT["id"], "started_at": _BOOT["started_at"], "commit": _BOOT["commit"]}


def _service_manager() -> str | None:
    try:
        from agents.core import lifecycle_ledger

        return lifecycle_ledger.manager() or None
    except Exception:  # noqa: BLE001 — who starts Nerva is a detail of the record
        return None


def _note_restart(record: dict, by: str) -> None:
    """The restart this record waits for: *by* is ``nerva`` when this hub asks for its own, and
    ``owner`` when a person has to start Nerva."""
    record["restart_evidence"] = {
        "requested_at": time.time(), "by": by, "manager": _service_manager() if by == "nerva" else None,
        # a command at the computer is no start of Nerva: there is no process to replace
        "before": _this_start() if _BOOT["started_at"] is not None else None, "after": None, "ready_at": None}


def _note_started(record: dict) -> None:
    """This start of Nerva answers the restart the record waits for."""
    seen = record.get("restart_evidence")
    if not isinstance(seen, dict):
        seen = {"requested_at": None, "by": None, "before": None, "ready_at": None}
    before = seen.get("before") if isinstance(seen.get("before"), dict) else {}
    record["restart_evidence"] = {**seen, "manager": _service_manager() or seen.get("manager"), "after": _this_start(),
                                  "new_process": before.get("start") != _BOOT["id"] if before else None}


def _pending_path() -> Path:
    return state_dir() / "pending.json"


def _remember_card(kind: str, task_id: int, payload: dict) -> None:
    with _STATE_LOCK:
        rows = _read_json(_pending_path()) or {}
        rows[kind] = {"task_id": task_id, "payload": payload, "at": time.time()}
        _write_json(_pending_path(), rows)


def _take_card(kind: str, task: Any, keys: tuple[str, ...]) -> tuple[dict | None, str | None]:
    """The recorded request for ``task`` when its payload is unchanged: ``(payload, None)``,
    else ``(None, reason)``. The record is consumed, so a card applies once."""
    with _STATE_LOCK:
        rows = _read_json(_pending_path()) or {}
        row = rows.get(kind)
        if not isinstance(row, dict) or row.get("task_id") != getattr(task, "id", None):
            return None, "not_requested"
        payload = getattr(task, "payload", None) or {}
        expected = row.get("payload") or {}
        if any(payload.get(k) != expected.get(k) for k in keys):
            return None, "payload_changed"
        rows.pop(kind, None)
        _write_json(_pending_path(), rows)
        return dict(expected), None


# ── git ────────────────────────────────────────────────────────────────────────

def _git(*args: str, cfg: tuple[str, ...] = (), isolated: bool = False, env_extra: dict | None = None,
         timeout: float = 60, noted: dict | None = None) -> tuple[int, str, str]:
    """git in the hub's checkout: G21's fixed argv and minimal environment, plus ``-c`` pins.
    ``isolated`` also ignores the global and system git configuration. ``noted`` is the record
    of an update in flight: it names the running git until that one has ended."""
    flat: list[str] = []
    for item in cfg:
        flat += ["-c", item]

    def once() -> tuple[int, str, str]:
        env = hub_update._git_env()
        if isolated:
            env.update({"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
        if env_extra:
            env.update(env_extra)
        argv = hub_update._git_argv(*flat, *args)
        try:
            if noted is not None:
                return _git_noted(argv, env, timeout, noted)
            done = subprocess.run(argv, cwd=hub_update.repo_root(),  # nosec B603 B607
                                  capture_output=True, text=True, timeout=timeout, env=env, check=False)
        except FileNotFoundError:
            return 127, "", "git is not installed"
        except subprocess.TimeoutExpired:
            return 124, "", "git timed out"
        except OSError as exc:
            return 126, "", type(exc).__name__
        return done.returncode, done.stdout.strip(), done.stderr.strip()

    done = once()
    return once() if done[0] not in (0, 124) and hub_update.other_git() else done


def _git_noted(argv: list[str], env: dict, timeout: float, record: dict) -> tuple[int, str, str]:
    """A git that writes the checkout. The hub may be killed while it runs and it goes on alone:
    the record names it, so the next start waits for it instead of working beside it."""
    proc = subprocess.Popen(argv, cwd=hub_update.repo_root(), stdin=subprocess.DEVNULL,  # nosec B603
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    _note_helper(record, proc.pid)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    finally:
        if proc.poll() is not None:
            _note_helper(record, None)
    return proc.returncode, out.strip(), err.strip()


def _process(pid: int) -> dict:
    """What tells a process from a later one with the same number."""
    return {"pid": pid, "start": exec_cache._start_token(pid), "at": time.time()}


def _running(mark: Any) -> bool:
    """Whether the process a record names still runs (never this one)."""
    if not isinstance(mark, dict) or type(mark.get("pid")) is not int:
        return False
    return 0 < mark["pid"] != os.getpid() and exec_cache._pid_alive(mark["pid"], str(mark.get("start") or ""))


def _note_helper(record: dict | None, pid: int | None) -> None:
    """Keep in the record on disk which git or pip works for it right now."""
    if not isinstance(record, dict):
        return
    if pid is None:
        record.pop("helper", None)
    else:
        record["helper"] = _process(pid)
    on_disk = current()
    if on_disk is not None and on_disk.get("id") == record.get("id"):
        _save_current(record)


def _rev(ref: str) -> str | None:
    code, out, _ = _git("rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}")
    return out if code == 0 and _HEX_SHA.match(out) else None


def head() -> str | None:
    return _rev("HEAD")


def _dirty() -> bool | None:
    code, out, _ = _git("status", "--porcelain", "--untracked-files=no")
    return bool(out) if code == 0 else None


def _untracked() -> tuple[str, bool] | None:
    """What stands for the files git does not track, by name, and whether anything else differs.
    They are not in a stash, so the same ones have to be there when it comes back."""
    code, out, _ = _git("status", "--porcelain", "--untracked-files=all")
    if code != 0:
        return None
    names = [line for line in out.splitlines() if line.startswith("??")]
    return hashlib.sha256("\n".join(sorted(names)).encode("utf-8", "replace")).hexdigest(), len(names) != len(out.splitlines())


def _tree_clean_for_stash_restore() -> bool | None:
    """Whether the whole worktree, including untracked paths, is safe to replay into."""
    code, out, _ = _git("status", "--porcelain", "--untracked-files=all")
    return not bool(out) if code == 0 else None


def _only_known_untracked(receipt: dict) -> bool:
    """Nothing differs but the untracked files that were there when the stash was made."""
    seen = _untracked() if isinstance(receipt.get("untracked"), str) else None
    return seen is not None and not seen[1] and seen[0] == receipt["untracked"]


def _version_at(commit: str) -> str | None:
    code, out, _ = _git("show", f"{commit}:agents/__init__.py")
    match = _VERSION.search(out) if code == 0 else None
    return match.group(1) if match else None


def _tag_name_matches(tag: str) -> bool:
    """An annotated tag object carries its own name (``tag <name>`` in its header); a signed
    tag re-pointed under another ref name is refused. A lightweight tag has no object (and no
    signature: ``verify-tag`` refuses it anyway)."""
    code, kind, _ = _git("cat-file", "-t", f"refs/tags/{tag}")
    if code != 0 or kind != "tag":
        return True
    code, out, _ = _git("cat-file", "tag", f"refs/tags/{tag}")
    if code != 0:
        return False
    for line in out.split("\n\n", 1)[0].splitlines():
        if line.startswith("tag "):
            return line[4:] == tag
    return False


def lock_problem(text: str) -> str | None:
    """Why a dependency lock is refused, or None. The installer runs pip with
    ``--require-hashes --only-binary :all: --no-deps``: only wheels whose sha256 the lock pins
    are installed, nothing is built (no ``setup.py`` or build backend runs) and no dependency
    is resolved. What still runs is the installed code itself (imported by the restarted hub,
    including any ``.pth`` file a wheel ships, at interpreter start). A lock line can carry
    pip options that loosen this, so only ``name==version [; marker]`` requirements with
    ``--hash=`` options are accepted: any option line (``--no-binary``, ``--no-build-isolation``,
    ``--index-url``, ``-r``/``-c``/``-e``, …), any other per-requirement option, and any direct
    URL or path reference refuse the lock."""
    logical: list[str] = []
    buf = ""
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0] if not raw.lstrip().startswith("#") else ""
        if line.rstrip().endswith("\\"):
            buf += line.rstrip()[:-1] + " "
            continue
        buf += line
        if buf.strip():
            logical.append(buf.strip())
        buf = ""
    if buf.strip():
        logical.append(buf.strip())
    if not logical:
        return "the lock lists no requirement"
    for line in logical:
        if line.startswith("-"):
            return f"the lock carries a pip option line ({line.split()[0][:60]})"
        tokens = re.sub(r";.*?(?=\s--|$)", " ", line).split()   # an environment marker is not an option
        if not tokens or not _LOCK_REQ.fullmatch(tokens[0]):
            return f"not a pinned name==version requirement: {tokens[0][:60] if tokens else line[:60]}"
        for token in tokens[1:]:
            if not _LOCK_HASH.match(token):
                return f"an option other than --hash on {tokens[0][:60]}: {token[:60]}"
        if not any(_LOCK_HASH.match(t) for t in tokens[1:]):
            return f"{tokens[0][:60]} has no --hash"
    return None


def lock_names(text: str) -> set[str]:
    """The normalised project names a lock pins (PEP 503 normalisation)."""
    names = set()
    for raw in text.splitlines():
        match = _LOCK_REQ.match(raw.strip())
        if match:
            names.add(re.sub(r"[-_.]+", "-", match.group(1)).lower())
    return names


def _file_at(commit: str, path: str) -> str | None:
    code, out, _ = _git("show", f"{commit}:{path}")
    return out if code == 0 else None


# ── trust ──────────────────────────────────────────────────────────────────────

def ssh_fingerprint(key_line: str) -> str:
    """OpenSSH's ``SHA256:`` fingerprint of a public key line (what ``ssh-keygen -l`` prints)."""
    match = _SSH_KEY.match(key_line.strip())
    if not match:
        raise UpdateRefused("invalid_key", "an SSH public key line: '<type> <base64> [comment]'")
    try:
        blob = base64.b64decode(match.group(2), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise UpdateRefused("invalid_key", "the key's base64 does not decode") from exc
    # The blob starts with its own type name; a mismatch is not that key.
    if len(blob) < 4 or blob[4:4 + int.from_bytes(blob[:4], "big")].decode("ascii", "replace") != match.group(1):
        raise UpdateRefused("invalid_key", "the key's type does not match its contents")
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def _trust_path() -> Path:
    return state_dir() / "trust.json"


def trust() -> dict | None:
    record = _read_json(_trust_path())
    return record if record and record.get("mode") in TRUST_MODES else None


def trust_status() -> dict:
    """What the owner pinned, without key material: mode, fingerprints or commit, when, who."""
    record = trust()
    if record is None:
        return {"configured": False, "mode": None,
                "detail": "no trusted signing key or pinned commit: every apply is refused until the "
                          "owner pins one (an approval card at the irreversible tier)"}
    view = {"configured": True, "mode": record["mode"], "set_at": record.get("set_at"),
            "set_by": record.get("set_by")}
    if record["mode"] == "pinned":
        view["commit"] = record.get("commit")
    else:
        view["fingerprints"] = [k.get("fingerprint") for k in record.get("keys") or []]
        if record["mode"] == "ssh":
            view["principals"] = [k.get("principal") for k in record.get("keys") or []]
    return view


def gnupg_home_env(home: Path) -> str:
    """Format ``GNUPGHOME`` for the active ``gpg`` binary (MSYS2 ``/c/...`` vs native path)."""
    resolved = Path(home).resolve()
    if os.name == "nt" and resolved.drive:
        gpg_bin = shutil.which("gpg", path=hub_update._git_env().get("PATH")) or shutil.which("gpg")
        if gpg_bin and (Path(gpg_bin).resolve().parent / "msys-2.0.dll").is_file():
            return f"/{resolved.drive[0].lower()}{resolved.as_posix()[2:]}"
    return str(resolved)


def _gpg_env(home: Path) -> dict[str, str]:
    base = hub_update._git_env()
    env = {"PATH": base.get("PATH", os.defpath), "GNUPGHOME": gnupg_home_env(home), "LC_ALL": "C"}
    for key in ("SYSTEMROOT", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR"):
        if key in base:
            env[key] = base[key]
    return env


def _gpg(home: Path, *args: str, data: str | None = None) -> tuple[int, str, str]:
    try:
        done = subprocess.run(["gpg", "--batch", "--no-tty", "--no-autostart", *args],  # nosec B603 B607
                              input=data, capture_output=True, text=True, timeout=GPG_TIMEOUT_S,
                              env=_gpg_env(home), check=False)
    except FileNotFoundError:
        return 127, "", "gpg is not installed"
    except subprocess.TimeoutExpired:
        return 124, "", "gpg timed out"
    return done.returncode, done.stdout, done.stderr


def _new_gnupg_home(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True)
    (path / "gpg.conf").write_text("no-auto-key-retrieve\nno-autostart\nno-greeting\n", encoding="utf-8")


def _import_gpg(home: Path, armored: str) -> set[str]:
    """Import ``armored`` into the fresh keyring ``home``; the primary fingerprints in it."""
    _new_gnupg_home(home)
    code, out, err = _gpg(home, "--status-fd", "1", "--import", data=armored)
    # gpg exits 2 after a good import when it cannot reach an agent (a socket path too long
    # under a deep data root): the import's own status line, then the key list below, decide.
    if code != 0 and "[GNUPG:] IMPORT_OK" not in out:
        raise UpdateRefused("invalid_key", f"gpg could not import the key block ({err.strip()[-200:]})")
    code, out, _ = _gpg(home, "--with-colons", "--fixed-list-mode", "--list-keys")
    primaries: set[str] = set()
    expect_fpr = False
    for line in out.splitlines():
        fields = line.split(":")
        if fields[0] == "pub":
            expect_fpr = True
        elif fields[0] == "fpr" and expect_fpr and len(fields) > 9:
            primaries.add(fields[9].upper())
            expect_fpr = False
        elif fields[0] == "sub":
            expect_fpr = False
    return primaries


def _normalise_trust(body: dict) -> dict:
    """The trust record a request asks for, validated; raises :class:`UpdateRefused`."""
    mode = body.get("mode")
    if mode not in TRUST_MODES:
        raise UpdateRefused("invalid_mode", "mode is ssh, gpg or pinned")
    if mode == "pinned":
        commit = str(body.get("commit") or "").strip().lower()
        if not _HEX_SHA.match(commit):
            raise UpdateRefused("invalid_commit", "a full 40- (or 64-) hex commit id")
        return {"mode": "pinned", "commit": commit}
    if mode == "ssh":
        principal = str(body.get("principal") or "owner")
        if not _PRINCIPAL.match(principal):
            raise UpdateRefused("invalid_principal")
        lines = [str(k).strip() for k in body.get("keys") or [] if str(k).strip()]
        if not 1 <= len(lines) <= MAX_KEYS:
            raise UpdateRefused("invalid_key", f"one to {MAX_KEYS} SSH public keys")
        keys, seen = [], set()
        for line in lines:
            fpr = ssh_fingerprint(line)
            if fpr not in seen:
                seen.add(fpr)
                kind, blob = _SSH_KEY.match(line).group(1, 2)   # the comment is dropped
                keys.append({"principal": principal, "key": f"{kind} {blob}", "fingerprint": fpr})
        return {"mode": "ssh", "keys": keys}
    armored = str(body.get("public_key") or "")
    if not armored.strip().startswith("-----BEGIN PGP PUBLIC KEY BLOCK-----") or len(armored) > MAX_ARMOR_BYTES:
        raise UpdateRefused("invalid_key", "an ASCII-armored OpenPGP public key block")
    declared = {str(f).replace(" ", "").upper() for f in body.get("fingerprints") or []}
    if not declared or not all(_GPG_FPR.match(f) for f in declared) or len(declared) > MAX_KEYS:
        raise UpdateRefused("invalid_fingerprint", "the primary key fingerprints, declared explicitly")
    with tempfile.TemporaryDirectory(prefix="nerva-gpg-") as tmp:
        found = _import_gpg(Path(tmp) / "home", armored)
    if found != declared:
        raise UpdateRefused("fingerprint_mismatch",
                            f"the block holds {sorted(found)}, the request declared {sorted(declared)}")
    return {"mode": "gpg", "keys": [{"fingerprint": f, "armored": armored} for f in sorted(declared)]}


#: The longest piece of a key block a card carries: a signed card bounds every string.
_ARMOR_PIECE = 16_000


def _card_trust(record: dict) -> dict:
    """*record* as its card carries it: an OpenPGP block once (not once per key), in pieces."""
    if record["mode"] != "gpg":
        return record
    armored = record["keys"][0]["armored"]
    return {"mode": "gpg", "fingerprints": [k["fingerprint"] for k in record["keys"]],
            "public_key": [armored[i:i + _ARMOR_PIECE] for i in range(0, len(armored), _ARMOR_PIECE)]}


def _trust_of_card(carried: dict) -> dict:
    """The record :func:`_card_trust` carried; a card queued before it holds the record itself."""
    if carried.get("mode") != "gpg" or "public_key" not in carried:
        return carried
    armored = "".join(carried["public_key"])
    return {"mode": "gpg", "keys": [{"fingerprint": f, "armored": armored} for f in carried["fingerprints"]]}


def request_trust(orch: Any, body: dict, *, requested_by: str = "owner") -> dict:
    """Queue a ``hub.update_trust`` card for the trust the owner asks for."""
    from agents.core.autonomy import irreversible

    record = _normalise_trust(body)
    payload = {"operation": TRUST_KIND, "trust": _card_trust(record),
               "trust_sha256": hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()}
    previous = trust_status()
    shown = {"mode": record["mode"]}
    if record["mode"] == "pinned":
        shown["commit"] = record["commit"]
    else:
        shown["fingerprints"] = [k["fingerprint"] for k in record["keys"]]
    preview = {"action": "Change which code Nerva may update itself to",
               "new_trust": shown,
               "replaces": {k: v for k, v in previous.items() if k in ("mode", "fingerprints", "commit")}
               if previous.get("configured") else "nothing (no trust configured yet)",
               "effect": "from now on an update applies only a commit signed by these keys"
               if record["mode"] != "pinned" else "from now on an update applies only this exact commit"}
    queued = irreversible.enqueue(orch, TRUST_KIND, title=f"Pin update trust: {record['mode']}",
                                  payload=payload, preview=preview)
    if "pending" not in queued:
        raise UpdateRefused(str(queued.get("refused") or "approval_queue_unavailable"), queued.get("detail") or "")
    _remember_card(TRUST_KIND, queued["pending"], payload)
    _audit(orch, requested_by, "hub.update.trust_requested", f"trust change requested ({record['mode']})",
           {"mode": record["mode"], "task_id": queued["pending"]})
    return {"pending": queued["pending"], "mode": record["mode"]}


def _write_trust(record: dict, approved_by: str, task_id: Any) -> None:
    base = state_dir()
    base.mkdir(parents=True, exist_ok=True)
    signers = base / "allowed_signers"
    gnupg = base / "gnupg"
    if record["mode"] == "gpg":
        fresh = base / f"gnupg.{uuid.uuid4().hex[:8]}"
        found = _import_gpg(fresh, record["keys"][0]["armored"])
        if found != {k["fingerprint"] for k in record["keys"]}:
            shutil.rmtree(fresh, ignore_errors=True)
            raise UpdateRefused("fingerprint_mismatch")
        shutil.rmtree(gnupg, ignore_errors=True)
        os.replace(fresh, gnupg)
    else:
        shutil.rmtree(gnupg, ignore_errors=True)
    lines = [f'{k["principal"]} namespaces="git" {k["key"]}' for k in record.get("keys") or []
             if record["mode"] == "ssh"]
    signers.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    _write_json(_trust_path(), {**record, "set_at": time.time(), "set_by": approved_by, "task_id": task_id})


def _verify_cfg(mode: str) -> tuple[tuple[str, ...], dict]:
    base = state_dir()
    signers = base / "allowed_signers"
    if mode == "ssh":
        return (("gpg.ssh.program=ssh-keygen", f"gpg.ssh.allowedSignersFile={signers}",
                 f"gpg.program={_NO_PROGRAM}", f"gpg.x509.program={_NO_PROGRAM}"), {})
    return ((f"gpg.ssh.program={_NO_PROGRAM}", f"gpg.ssh.allowedSignersFile={signers}",
             "gpg.program=gpg", f"gpg.x509.program={_NO_PROGRAM}"), {"GNUPGHOME": gnupg_home_env(base / "gnupg")})


def verify_target(commit: str, tag: str | None = None) -> dict:
    """Whether ``commit`` (or the tag ``tag`` that points at it) is one the owner trusts:
    ``{"trusted": bool, "how": …, "signer": fingerprint, "reason": …}``."""
    record = trust()
    if record is None:
        return {"trusted": False, "reason": "no_trust_configured"}
    if record["mode"] == "pinned":
        ok = commit == record.get("commit")
        return {"trusted": ok, "how": "pinned", "reason": None if ok else "not_the_pinned_commit"}
    allowed = {k.get("fingerprint") for k in record.get("keys") or []}
    cfg, env = _verify_cfg(record["mode"])
    good = ("G",) if record["mode"] == "ssh" else ("G", "U")   # gpg: our keyring holds only trusted keys
    # A closing field keeps the split stable: str.strip() treats \x1f as whitespace, so an empty
    # last field (%GP is empty for an SSH signature) would otherwise vanish with it.
    code, out, _ = _git("log", "-1", "--format=%G?%x1f%GF%x1f%GP%x1fend", commit, "--", cfg=cfg, isolated=True,
                        env_extra=env)
    parts = out.split("\x1f") if code == 0 else []
    if len(parts) == 4 and parts[3] == "end":
        status, fpr, primary = parts[0], parts[1].upper() if record["mode"] == "gpg" else parts[1], parts[2].upper()
        signer = next((f for f in (fpr, primary) if f in allowed), None)
        if status in good and signer:
            return {"trusted": True, "how": "signed_commit", "signer": signer, "reason": None}
    if tag:
        tag_commit = _rev(f"refs/tags/{tag}")
        if tag_commit == commit and not _tag_name_matches(tag):
            return {"trusted": False, "reason": "tag_name_mismatch",
                    "detail": f"the signed tag object behind refs/tags/{tag} names another tag: a signed "
                              "tag moved to a different name is not trusted under the new name"}
        if tag_commit == commit:
            code, out, err = _git("verify-tag", "--raw", "--end-of-options", f"refs/tags/{tag}", cfg=cfg,
                                  isolated=True, env_extra=env)
            if code == 0:
                text = out + "\n" + err
                if record["mode"] == "gpg":
                    seen = {f.upper() for line in text.splitlines() if line.startswith("[GNUPG:] VALIDSIG")
                            for f in (line.split()[2], line.split()[-1])}
                else:
                    seen = set(_SSH_FPR.findall(text))
                signer = next(iter(seen & allowed), None)
                if signer:
                    return {"trusted": True, "how": "signed_tag", "signer": signer, "reason": None}
    return {"trusted": False, "reason": "signature_not_trusted",
            "detail": "the target carries no good signature by a pinned key (unsigned, signed by another "
                      "key, or the signature does not verify)"}


def trust_unreadable() -> bool:
    """A record of pinned trust is there and cannot be used: never the same as none was pinned."""
    return trust() is None and os.path.lexists(_trust_path())


def _trusted_here(payload: dict) -> dict:
    """:func:`verify_target` for a person who updates at this computer with no hub running. With
    trust pinned the rule is the same. With none, only the newest commit of the branch the
    checkout follows is accepted: what ``git pull`` would bring, unsigned, and said to be so."""
    verdict = verify_target(payload["to"], payload.get("tag"))
    if verdict.get("reason") == "no_trust_configured" and trust_unreadable():
        return {"trusted": False, "reason": "trust_unreadable"}
    if verdict.get("reason") == "no_trust_configured" and payload["to"] == _tracked_head():
        return {"trusted": True, "how": "newest commit of the tracked branch, no signing key pinned", "signer": None}
    return verdict


def default_target_status() -> dict:
    """The default target (the pinned commit in ``pinned`` mode, else the tracked upstream)
    and its signature status against the pinned trust, for ``hub_update.check``:
    ``{"ref", "commit", "signature": "verified"|"unverified"|"no_trust"|"unknown", …}``."""
    try:
        commit, _tag, label = _target(None)
    except UpdateRefused:
        commit, label = None, None
    view: dict[str, Any] = {"ref": label, "commit": commit, "signature": "unknown", "how": None,
                            "signer": None, "reason": None}
    if commit is None:
        return view
    if trust() is None:
        view["signature"] = "no_trust"
        return view
    verdict = verify_target(commit)
    view.update(signature="verified" if verdict["trusted"] else "unverified", how=verdict.get("how"),
                signer=verdict.get("signer"), reason=verdict.get("reason"))
    return view


# ── the channel: which branch updates come from ────────────────────────────────

def _channel_path() -> Path:
    return state_dir() / "channel.json"


def _is_branch(name: Any) -> bool:
    return (isinstance(name, str) and name != "HEAD" and _REF.fullmatch(name) is not None
            and _git("check-ref-format", f"refs/heads/{name}")[0] == 0)


def channel() -> dict | None:
    """The branch the owner chose, or None: the one the checkout follows. A record that is there
    and cannot be used is refused, never read as no choice."""
    path = _channel_path()
    record = _read_json(path)
    if record is None and not os.path.lexists(path):
        return None
    if record is None or not hub_update._REMOTE.fullmatch(str(record.get("remote") or "")) \
            or not _is_branch(record.get("branch")):
        raise UpdateRefused("channel_unreadable", "the update channel you chose cannot be read: choose it again "
                                                  "(`nerva update channel set <remote>/<branch>`, or `clear`)")
    return record


def tracked() -> dict:
    """Where updates come from: ``{"source": "owner"|"checkout", "remote", "branch", "label",
    "ref"}``; ``ref`` is None when there is none."""
    if chosen := channel():
        remote, branch = chosen["remote"], chosen["branch"]
        return {"source": "owner", "remote": remote, "branch": branch, "label": f"{remote}/{branch}",
                "ref": f"refs/remotes/{remote}/{branch}", "set_at": chosen.get("set_at"), "set_by": chosen.get("set_by")}
    code, out, _ = hub_update._git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    label = out if code == 0 and out else None
    remote = hub_update._remote_of(label)
    return {"source": "checkout", "remote": remote, "branch": label.split("/", 1)[1] if remote and label else None,
            "label": label, "ref": "@{u}" if label else None}


def fetch_args(where: dict) -> list[str]:
    """The ``git fetch`` that brings the news of :func:`tracked`. A chosen branch is named: a clone of
    a single branch would not ask for another one."""
    args = ["fetch", "--prune", "--no-recurse-submodules", where["remote"]]
    if where["source"] == "owner":
        args.append(f"+refs/heads/{where['branch']}:{where['ref']}")
    return args


def _tracked_head() -> str | None:
    try:
        ref = tracked()["ref"]
    except UpdateRefused:
        return None
    return _rev(ref) if ref else None


def request_channel(orch: Any, branch: str | None, remote: str = "origin", *, requested_by: str = "owner") -> dict:
    """Queue a ``hub.update_channel`` card: take updates from *branch* of *remote*, or, for None,
    from the branch the checkout follows again."""
    from agents.core.autonomy import irreversible

    if hub_update._install_kind() != "git":
        raise UpdateRefused("not_a_git_checkout", hub_update.installed().refusal())
    try:
        before = tracked()
    except UpdateRefused:                    # unreadable: this request is what puts it right
        before = {"source": "owner", "label": "a choice that cannot be read"}
    if branch is None:
        if not os.path.lexists(_channel_path()):
            raise UpdateRefused("channel_unchanged", "updates already come from the branch the checkout follows")
        payload, label, tip = {"remote": None, "branch": None}, "the branch the checkout follows", None
    else:
        if not hub_update._REMOTE.fullmatch(remote) or remote not in _git("remote")[1].splitlines():
            raise UpdateRefused("unknown_remote", f"this checkout knows no remote {remote[:64]!r}")
        if not _is_branch(branch):
            raise UpdateRefused("invalid_branch", "the name of a branch, such as main")
        payload, label = {"remote": remote, "branch": branch}, f"{remote}/{branch}"
        if before["source"] == "owner" and before["label"] == label:
            raise UpdateRefused("channel_unchanged", f"updates already come from {label}")
        where = {"source": "owner", **payload, "ref": f"refs/remotes/{label}"}
        tip = _rev(where["ref"])
        if tip is None:
            code, _, err = hub_update._git(*fetch_args(where), timeout=CHANNEL_FETCH_S)
            tip = _rev(where["ref"]) if code == 0 else None
            if tip is None:
                said = hub_update.clean_line(err.splitlines()[-1]) if err else "no answer"
                raise UpdateRefused("unknown_branch", f"{label} was not found: {said}")
    payload = {"operation": CHANNEL_KIND, **payload}
    signed = trust()
    preview = {"action": "Change which branch Nerva takes its updates from",
               "from": before["label"] or "none", "to": label,
               **({"newest_commit": tip, "its_version": _version_at(tip) or "unknown"} if tip else {}),
               "trust": ("unchanged: only the one commit you pinned can be applied" if signed and signed["mode"] == "pinned"
                         else "unchanged: an update still needs a signature by a key you pinned" if signed
                         else "no signing key is pinned: an update made at this computer (UPDATE.bat) takes the newest "
                              "commit of this branch without checking a signature"),
               "effect": "from now on the update check, the plan and every update look at this branch. Nothing is "
                         "updated by this card, and the checkout is not switched or reset: while the running "
                         "version has commits this branch does not contain, no update is offered"}
    queued = irreversible.enqueue(orch, CHANNEL_KIND, title=f"Take updates from {label}"[:120], payload=payload,
                                  preview=preview)
    if "pending" not in queued:
        raise UpdateRefused(str(queued.get("refused") or "approval_queue_unavailable"), queued.get("detail") or "")
    _remember_card(CHANNEL_KIND, queued["pending"], payload)
    _audit(orch, requested_by, "hub.update.channel_requested", f"updates from {label} requested",
           {"from": before["label"], "to": label, "task_id": queued["pending"]})
    return {"pending": queued["pending"], "channel": label}


def _write_channel(payload: dict, approved_by: str, task_id: Any) -> str:
    if payload["branch"] is None:
        _channel_path().unlink(missing_ok=True)
        return "the branch the checkout follows"
    _write_json(_channel_path(), {"remote": payload["remote"], "branch": payload["branch"], "set_at": time.time(),
                                  "set_by": approved_by, "task_id": task_id})
    return f"{payload['remote']}/{payload['branch']}"


# ── the plan ───────────────────────────────────────────────────────────────────

def _target(ref: str | None) -> tuple[str | None, str | None, str | None]:
    """``(commit, tag-or-None, label)`` for the requested ref (default: the pinned commit, else
    the branch updates come from, :func:`tracked`)."""
    record = trust()
    if ref is None:
        if record and record["mode"] == "pinned":
            commit = record["commit"]
            return (_rev(commit), None, commit)
        where = tracked()
        return (_rev(where["ref"]) if where["ref"] else None, None,
                where["label"] if where["source"] == "owner" else "@{u}")
    if _HEX_SHA.match(ref):
        return (_rev(ref), None, ref)
    if not _REF.match(ref):
        raise UpdateRefused("invalid_ref")
    tag = ref if _rev(f"refs/tags/{ref}") else None
    return (_rev(f"refs/tags/{ref}") if tag else _rev(ref), tag, ref)


def _changed(src: str, dst: str) -> list[dict]:
    code, out, _ = _git("diff", "--no-renames", "--name-status", "--no-ext-diff", "--no-textconv", src, dst, "--")
    rows = []
    for line in out.splitlines() if code == 0 else []:
        status, _, path = line.partition("\t")
        if path:
            rows.append({"status": status[:1], "path": path})
    return rows


def _store_code(commit: str, paths: list[str]) -> tuple[set[str], bool]:
    """Which of ``paths`` hold store code at ``commit`` (:data:`_STORE_CODE`), read from the
    commit's tree with ``git grep`` — nothing from the working tree. ``(matches, ok)``: ``ok``
    is False when git could not answer, and the caller then assumes a migration."""
    if not paths:
        return set(), True
    found: set[str] = set()
    for i in range(0, len(paths), 200):
        chunk = paths[i:i + 200]
        code, out, _ = _git("grep", "-l", "-I", "-i", "-E", "--no-textconv", "-e", _STORE_CODE, commit, "--",
                            *[f":(literal){p}" for p in chunk], timeout=120)
        if code not in (0, 1):
            return found, False
        prefix = f"{commit}:"
        found.update(line[len(prefix):] if line.startswith(prefix) else line for line in out.splitlines() if line)
    return found, True


def _possible_migrations(src: str, dst: str, files: list[dict]) -> tuple[list[str], bool]:
    """Changed files that may migrate data when the restarted hub opens its stores: a name that
    looks like a migration, any changed ``.sql``, and any changed Python file under ``agents/``
    whose contents (at the target; at the source for a deleted file) hold DDL, a schema
    version, a migration list or an SQLite connect — the stores declare their migrations
    inline. ``(paths, certain)``: ``certain`` is False when the scan could not run, and the
    update is then treated as migrating (fail safe: the backup is restored on rollback)."""
    named = {r["path"] for r in files if r["path"].endswith(".py") and _MIGRATION.search(r["path"])}
    named |= {r["path"] for r in files if r["path"].endswith(".sql")}
    code_files = [r for r in files if r["path"].startswith("agents/") and r["path"].endswith(".py")]
    present = [r["path"] for r in code_files if r["status"] != "D"]
    gone = [r["path"] for r in code_files if r["status"] == "D"]
    hits_new, ok_new = _store_code(dst, present)
    hits_old, ok_old = _store_code(src, gone)
    return sorted(named | hits_new | hits_old), ok_new and ok_old


def _restart_ready() -> bool:
    return hub_update.restart_mode() == "self"


def plan(ref: str | None = None, dirty_policy: str = "refuse") -> dict:
    """What applying ``ref`` would do, and every reason it would be refused (read-only)."""
    body: dict[str, Any] = {"can_apply": False, "refused": [], "from": None, "to": None, "target_ref": ref,
                            "tag": None, "commits": [], "commit_count": 0, "files": [], "file_count": 0,
                            "dependencies": {"lock": DEPENDENCY_LOCK, "changed": False, "loose_changed": [],
                                             "command": None, "refused": None, "added": []},
                            "migrations": [], "migrations_uncertain": False, "frontend_changed": False,
                            "hud_bundle_changed": False, "commit_count_exact": True, "from_version": None, "to_version": None,
                            "trust": trust_status(), "verdict": None, "dirty": None, "dirty_policy": dirty_policy,
                            "restart": hub_update.restart_mode()}
    refused: list[str] = body["refused"]
    if dirty_policy not in DIRTY_POLICIES:
        raise UpdateRefused("invalid_dirty_policy", "refuse or stash")
    install = hub_update._install_kind()
    if install != "git":
        refused.append("container" if install == "container" else "not_a_git_checkout")
        return body
    if not body["trust"]["configured"]:
        refused.append("no_trust_configured")
    if current() or _kept_from():
        refused.append("update_in_progress")
    if not _restart_ready():
        refused.append("restart_manual")
    src = head()
    body["from"] = src
    code, branch, _ = _git("symbolic-ref", "--quiet", "--short", "HEAD")
    if code != 0:
        refused.append("detached_head")
    dst, tag, label = _target(ref)
    body.update({"to": dst, "tag": tag, "target_ref": label})
    body["dirty"] = _dirty()
    if body["dirty"] and dirty_policy == "refuse":
        refused.append("dirty_tree")
    if src is None or dst is None:
        refused.append("target_unknown" if dst is None else "head_unknown")
        return body
    if src == dst:
        refused.append("up_to_date")
        return body
    code, _, _ = _git("merge-base", "--is-ancestor", src, dst)
    if code != 0:
        # HEAD ahead of the target has nothing to take from it, and nothing to give up for it
        ahead = _git("merge-base", "--is-ancestor", dst, src)[0] == 0
        refused.append("up_to_date" if ahead else "not_fast_forward")
        return body
    code, out, _ = _git("log", "--no-merges", f"--max-count={MAX_COMMITS}", "--format=%H%x1f%s", f"{src}..{dst}", "--")
    body["commits"] = [dict(zip(("sha", "subject"), line.split("\x1f", 1), strict=False))
                       for line in out.splitlines() if code == 0 and line]
    code, count, _ = _git("rev-list", "--count", f"{src}..{dst}")
    body["commit_count"] = int(count) if code == 0 and count.isdigit() else len(body["commits"])
    body["commit_count_exact"] = _git("rev-parse", "--is-shallow-repository")[1] == "false"
    files = _changed(src, dst)
    body["file_count"] = len(files)
    body["files"] = files[:MAX_FILES]
    paths = {row["path"] for row in files}
    deps = body["dependencies"]
    deps["changed"] = DEPENDENCY_LOCK in paths
    deps["loose_changed"] = sorted(p for p in paths if re.match(r"^requirements[^/]*\.txt$", p))
    if deps["changed"]:
        deps["command"] = " ".join(_pip_argv(hub_update.repo_root() / DEPENDENCY_LOCK))
        lock_text = _file_at(dst, DEPENDENCY_LOCK)
        deps["refused"] = lock_problem(lock_text) if lock_text is not None else "the target has no lock"
        if deps["refused"]:
            refused.append("lock_refused")
        old_lock = _file_at(src, DEPENDENCY_LOCK)
        if lock_text is not None and old_lock is not None:
            deps["added"] = sorted(lock_names(lock_text) - lock_names(old_lock))
    body["migrations"], certain = _possible_migrations(src, dst, files)
    body["migrations_uncertain"] = not certain
    body["frontend_changed"] = any(p.startswith(("frontend/", "package-lock.json")) for p in paths)
    body["hud_bundle_changed"] = any(p.startswith(HUD_BUNDLES) for p in paths)
    body["from_version"], body["to_version"] = _version_at(src), _version_at(dst)
    verdict = verify_target(dst, tag)
    body["verdict"] = verdict
    if body["trust"]["configured"] and not verdict["trusted"]:
        refused.append("untrusted_target")
    body["can_apply"] = not refused
    return body


def _plan_payload(p: dict) -> dict:
    return {"operation": APPROVAL_KIND, "from": p["from"], "to": p["to"], "target_ref": p["target_ref"],
            "tag": p["tag"], "dirty_policy": p["dirty_policy"], "from_version": p["from_version"],
            "to_version": p["to_version"], "dependencies_changed": p["dependencies"]["changed"],
            "migrations": bool(p["migrations"]) or bool(p.get("migrations_uncertain")),
            "signer": (p["verdict"] or {}).get("signer")}


_APPLY_KEYS = ("operation", "from", "to", "target_ref", "tag", "dirty_policy", "from_version", "to_version",
               "dependencies_changed", "migrations", "signer")


def _migration_line(p: dict) -> str:
    if p.get("migrations_uncertain"):
        return ("possible data migration: the changed files could not be scanned, so one is assumed (the "
                "pre-update backup is restored if the update is rolled back automatically)")
    if p["migrations"]:
        shown = ", ".join(p["migrations"][:20]) + (f" (+{len(p['migrations']) - 20} more)"
                                                   if len(p["migrations"]) > 20 else "")
        return (f"possible data migration in: {shown} (the pre-update backup is restored if the update is "
                "rolled back automatically)")
    return "none expected: the update changes no store code"


def _frontend_line(p: dict) -> str:
    if p.get("hud_bundle_changed"):
        return "the pages of Nerva change with it, and go back with a rollback: reload open pages afterwards"
    return ("source changed, but the built pages did not: rebuild the HUD (npm ci && npm run build in frontend/) "
            "after the update") if p["frontend_changed"] else "unchanged"


def request_apply(orch: Any, ref: str | None = None, dirty_policy: str = "refuse", *,
                  requested_by: str = "owner") -> dict:
    """Queue a ``hub.update`` card for the plan of ``ref``; raises :class:`UpdateRefused`."""
    from agents.core.autonomy import irreversible

    _refuse_under_stop(orch)
    p = plan(ref, dirty_policy)
    if not p["can_apply"]:
        if p["refused"][0] in NOT_BY_ITSELF:
            raise UpdateRefused(p["refused"][0], hub_update.installed().refusal())
        raise UpdateRefused(p["refused"][0], "; ".join([*p["refused"], *filter(None, [_kept_from()])]))
    payload = _plan_payload(p)
    preview = {
        "action": f"Update Nerva {p['from_version'] or '?'} → {p['to_version'] or '?'}",
        "from": p["from"], "to": p["to"], "target": p["target_ref"],
        "trust": f"{(p['verdict'] or {}).get('how')} · {(p['verdict'] or {}).get('signer') or ''}".strip(" ·"),
        "commits": p["commit_count"] if p.get("commit_count_exact", True)
        else f"about {p['commit_count']} (this clone does not hold the whole history)",
        "first_commits": [f"{c['sha'][:12]} {c.get('subject', '')}" for c in p["commits"][:10]],
        "files": p["file_count"],
        "dependencies": p["dependencies"]["command"] or "unchanged",
        "migrations": _migration_line(p),
        "frontend": _frontend_line(p),
        "dirty_tree": "stash the uncommitted changes first" if p["dirty"] else "clean",
        "effect": ("takes and verifies a full backup, fast-forwards the checkout to the target commit, "
                   "installs the hash-pinned lock if it changed, restarts Nerva and checks that it serves "
                   "the new version; if that check fails it returns to the current commit (the previous "
                   "lock reinstalled and the packages the new lock added removed; the backup restored "
                   "when a migration may have run, keeping the update trust and receipts as they are) "
                   "and restarts again"),
        "limits": AUTO_ROLLBACK_LIMITS,
    }
    queued = irreversible.enqueue(orch, APPROVAL_KIND, title=f"Update Nerva to {p['to'][:12]}",
                                  payload=payload, preview=preview)
    if "pending" not in queued:
        raise UpdateRefused(str(queued.get("refused") or "approval_queue_unavailable"), queued.get("detail") or "")
    _remember_card(APPROVAL_KIND, queued["pending"], payload)
    _audit(orch, requested_by, "hub.update.requested", f"update to {p['to']} requested",
           {"from": p["from"], "to": p["to"], "task_id": queued["pending"]})
    return {"pending": queued["pending"], "plan": p}


# ── the pipeline ───────────────────────────────────────────────────────────────

def _pip_argv(lock: Path) -> list[str]:
    return [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
            "--require-hashes", "--only-binary", ":all:", "--no-deps", "-r", str(lock)]


#: The record whose install runs in this process (one at a time: a second update is refused).
_INSTALLING: dict[str, dict | None] = {"record": None}


def _run_command(argv: list[str], timeout: float, live: Callable[[str], None] | None = None) -> tuple[int, str]:
    """Run *argv*: its exit code and the end of what it printed. *live* gets each line as it
    is printed (H160): an install can take minutes, and a silent log reads as a hung one."""
    if "install" not in argv:                      # taking a package away asks no other computer
        return _run_with(hub_update._git_env(), argv, timeout, live)
    try:
        with hub_update.declared_way():
            env = hub_update.way_out_env(
                "In a terminal, set HTTPS_PROXY to that address (and PIP_CERT to the file in NERVA_CA_BUNDLE, if you set "
                f"one), run `{_reinstall_command(whole=True)}`, then `nerva update repair` again")
            return _run_with(env, argv, timeout, live)
    except hub_update.NoWayOut as exc:
        return 126, str(exc)


def _run_with(env: dict[str, str], argv: list[str], timeout: float,
              live: Callable[[str], None] | None) -> tuple[int, str]:
    env.update({"PIP_NO_INPUT": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PYTHONUNBUFFERED": "1"})
    try:
        proc = subprocess.Popen(argv, cwd=hub_update.repo_root(), stdin=subprocess.DEVNULL,  # nosec B603
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", env=env)
    except OSError as exc:
        return 126, type(exc).__name__
    tail: deque[str] = deque(maxlen=200)

    def _read() -> None:
        for line in proc.stdout or ():
            tail.append(line[:4000])
            if live is not None and line.strip():
                live(line.rstrip())

    reader = threading.Thread(target=_read, name="hub-update-output", daemon=True)
    reader.start()
    _note_helper(_INSTALLING["record"], proc.pid)
    try:
        code = proc.wait(timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        code = 124
    _note_helper(_INSTALLING["record"], None)
    reader.join(5)   # a grandchild that keeps the pipe open is not waited for
    return code, "timed out" if code == 124 else "".join(tail)[-4000:]


def _pip_environment_ready(log) -> bool:
    """Refuse pip mutation outside an active venv or with a failed POSIX owner scan."""
    if sys.prefix == sys.base_prefix:
        log("pip mutation refused: the running interpreter is not inside a virtual environment")
        return False
    try:
        report = preflight_venv(sys.prefix)
    except Exception as exc:  # noqa: BLE001 — unreadable inspection fails closed
        log(f"pip mutation refused: virtual environment inspection failed ({type(exc).__name__})")
        return False
    if not isinstance(report, dict):
        log("pip mutation refused: virtual environment inspection returned an invalid result")
        return False
    if report.get("state") == "ownership_unchecked_windows" and report.get("ok") is True:
        log("virtual environment ownership check is unavailable on Windows; continuing without ACL parity")
        return True
    if report.get("ok") is not True:
        reason = report.get("reason")
        safe_reason = reason if isinstance(reason, str) else "ownership check failed"
        log("pip mutation refused: virtual environment ownership preflight: " + safe_reason[:240]
            + "; recreate the environment under the Nerva runtime account")
        return False
    return True


def install_dependencies(log) -> bool:
    """Install the hash-pinned lock now on disk (wheels only, no dependency resolution); a lock
    :func:`lock_problem` refuses is never handed to pip."""
    lock = hub_update.repo_root() / DEPENDENCY_LOCK
    try:
        problem = lock_problem(lock.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        problem = f"unreadable ({type(exc).__name__})"
    if problem:
        log(f"{DEPENDENCY_LOCK} refused: {problem}")
        return False
    argv = _pip_argv(lock)
    if not _pip_environment_ready(log):
        return False
    log("$ " + " ".join(argv))
    code, _out = _pip(argv, log)
    if code == 0:
        _anchor_macos_venv(log)
    return code == 0


def _pip(argv: list[str], log) -> tuple[int, str]:
    """Run pip with its output in the log: live for the page that follows the action, and its
    last 20 lines for the receipt."""
    live = getattr(log, "live", None)
    _INSTALLING["record"] = getattr(log, "receipt", None)
    try:
        code, out = _run_command(argv, PIP_TIMEOUT_S, live) if live else _run_command(argv, PIP_TIMEOUT_S)
    finally:
        _INSTALLING["record"] = None
        importlib.invalidate_caches()   # what was just installed can be imported here
    if live and code in (124, 126):
        live(out)   # not a line the command printed: it timed out, or could not start
    keep = getattr(log, "keep", log) if live else log
    for line in out.splitlines()[-20:]:
        if line.strip():
            keep(line)
    return code, out


def _anchor_macos_venv(log) -> None:
    """Refresh macOS TCC interpreter anchoring on hub update/rollback without ever raising (H690)."""
    if sys.platform != "darwin" or sys.prefix == sys.base_prefix:
        return
    try:
        from agents.core.macos_tcc_anchor import anchor_venv_interpreter

        anchor_venv_interpreter(Path(sys.prefix), log=log)
    except Exception:  # noqa: BLE001 — H690 requires update anchoring never to raise
        return


class _Logger:
    """Lines go to the ops action the HUD follows and to the receipt."""

    def __init__(self, record: dict | None, receipt: dict, say: Callable[[str], None] | None = None):
        self.action = record
        self.receipt = receipt
        self.say = say          # a person at a terminal follows it there, with no hub running

    def __call__(self, line: str) -> None:
        if self.live is not None:
            self.live(line)
        self.keep(line)

    @property
    def live(self) -> Callable[[str], None] | None:
        """Where a line goes that only a page following the action needs, or None."""
        return (lambda line: hub_update._log(self.action, line)) if self.action is not None else self.say

    def keep(self, line: str) -> None:
        clean = hub_update.clean_line(line)
        logger.info("update: %s", clean)
        lines = self.receipt.setdefault("log", [])
        lines.append(clean)
        del lines[:-hub_update.MAX_LOG_LINES]   # a long log keeps how it ended


#: Where the lines of an update go when a person runs it at a terminal.
_SAY: dict[str, Callable[[str], None] | None] = {"to": None}


def _logger_for(receipt: dict) -> _Logger:
    """The log of a receipt this hub took up after a restart."""
    return _Logger(hub_update.live(receipt.get("action_id")), receipt, _SAY["to"])


def _backup(log, label: str) -> dict:
    from agents.core import backup

    log("backing up the data before anything changes (this can take minutes)")
    made = backup.create_backup(label=label)
    name = Path(made["archive"]).name
    log(f"backup {name} created ({made.get('file_count')} files)")
    report = backup.verify_backup(made["archive"])
    log(f"backup {name} verified: {'ok' if report.get('ok') else report.get('problem')}")
    return {"name": name, "ok": bool(report.get("ok")), "problem": report.get("problem")}


_KEEP_PACKAGES = frozenset({"pip", "setuptools", "wheel"})


def _uninstall_argv(names: list[str]) -> list[str]:
    return [sys.executable, "-m", "pip", "uninstall", "--disable-pip-version-check", "--no-input", "-y", *names]


def uninstall_packages(names: list[str], log) -> bool:
    """Remove the packages a rolled-back lock added (names come from the lock, validated)."""
    argv = _uninstall_argv(names)
    if not _pip_environment_ready(log):
        return False
    log("$ " + " ".join(argv))
    code, _out = _pip(argv, log)
    return code == 0


def _reinstall_command(*, whole: bool = False) -> str:
    """The install as a line for a terminal. ``whole``: also over packages pip takes for installed."""
    argv = _pip_argv(hub_update.repo_root() / DEPENDENCY_LOCK) + (["--ignore-installed"] if whole else [])
    shown = subprocess.list2cmdline if os.name == "nt" else shlex.join
    return f"cd {shown([str(hub_update.repo_root())])} && {shown(argv)}"


def _files_back(commit: str, leaving: str, log) -> str | None:
    """Put the files of a checkout git was cut off in back on ``commit``; the problem, or None."""
    done = update_repair.put_back(hub_update.repo_root(), commit, leaving, _raw_git)
    if not done["ok"]:
        log(f"the files could not be put back on {commit[:12]}: {done['problem']}")
        return "git_reset_failed"
    changed = len(done["restored"]) + len(done["removed"])
    log(f"files back on {commit[:12]}: {changed} half-applied file(s) put right")
    if done["kept"]:
        log(f"kept as they are, because they hold changes of yours: {', '.join(done['kept'][:10])}")
    return None


def _raw_git(*args: str, data: bytes | None = None) -> tuple[int, bytes, str]:
    return update_repair.run_git(hub_update.repo_root(), *args, data=data, program=hub_update._GIT_PROGRAM["path"])


def reinstall_damaged(log) -> bool:
    """Install again the packages whose files are not all there: pip was cut off in them, and it
    calls such a package satisfied because its version is right (H695)."""
    lock = hub_update.repo_root() / DEPENDENCY_LOCK
    try:
        text = lock.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    names = {name for name, problem in update_repair.package_problems(text).items() if problem == "damaged"}
    if not names:
        return True
    if lock_problem(text) or not _pip_environment_ready(log):
        return False
    log(f"packages with missing files, installing them again: {', '.join(sorted(names))}")
    with tempfile.TemporaryDirectory(prefix="nerva-lock-") as folder:
        part = Path(folder) / DEPENDENCY_LOCK
        part.write_text("\n".join(row[3] for row in update_repair.lock_rows(text) if row[0] in names) + "\n",
                        encoding="utf-8")
        argv = _pip_argv(part)
        argv[argv.index("install") + 1:argv.index("install") + 1] = ["--ignore-installed"]
        for name in names:
            _forget_unfinished(name)
        code, _out = _pip(argv, log)
    return code == 0


def _forget_unfinished(name: str) -> None:
    """Drop the description of a package that lists no files: beside the new one it would go on
    answering for the package."""
    for dist in importlib.metadata.distributions(path=[p for p in sys.path if Path(p).name == "site-packages"]):
        where = getattr(dist, "_path", None)
        if where is not None and not dist.read_text("RECORD") and update_repair._canonical(dist.metadata["Name"] or "") == name:
            shutil.rmtree(where, ignore_errors=True)


def _return_to(commit: str, log, *, reinstall: bool, leaving: str | None = None, cut_off: bool = False) -> dict:
    """Move the checkout back to ``commit`` (``git reset --keep``); when the lock changed,
    reinstall the lock now on disk and remove the packages the lock of ``leaving`` added
    (pip-sync style). ``{"git": bool, "deps": True|False|None, "reason", "remaining"}``:
    ``deps`` False means the previous dependencies are NOT in place. ``cut_off``: git or pip may
    have been stopped in the middle, so files and packages can be half written (H695)."""
    out: dict[str, Any] = {"git": False, "deps": None, "reason": None, "remaining": []}
    if cut_off and leaving:
        if problem := _files_back(commit, leaving, log):
            out["reason"] = problem
            return out
    else:
        code, _, err = _git("reset", "--keep", commit, noted=getattr(log, "receipt", None))
        log(f"git reset --keep {commit[:12]}: {'ok' if code == 0 else err[-200:]}")
        if code != 0:
            out["reason"] = "git_reset_failed"
            return out
    out["git"] = True
    if not reinstall:
        return out
    log("reinstalling the previous dependency lock")
    if not install_dependencies(log) or (cut_off and not reinstall_damaged(log)):
        out.update(deps=False, reason="dependency_reinstall_failed")
        log("the previous dependency lock did NOT reinstall: the previous code now runs on the new "
            f"dependencies until it does — with Nerva stopped, run: {_reinstall_command()}")
        return out
    out["deps"] = True
    old_lock = _file_at(commit, DEPENDENCY_LOCK)
    new_lock = _file_at(leaving, DEPENDENCY_LOCK) if leaving else None
    if old_lock is None or new_lock is None or not lock_names(old_lock):
        if leaving:
            log("could not read both locks: packages the new lock added (if any) are left installed")
            out["remaining"] = ["(unknown: a lock could not be read)"]
        return out
    extras = sorted(lock_names(new_lock) - lock_names(old_lock) - _KEEP_PACKAGES)
    if extras:
        log(f"removing the packages the new lock added: {', '.join(extras)}")
        if not uninstall_packages(extras, log):
            out["remaining"] = extras
            log(f"could not remove {', '.join(extras)}: they stay installed (unused by the previous code); "
                f"remove them with: {' '.join(_uninstall_argv(extras))}")
    return out


def _name_in_lock(kind: str, receipt: dict) -> None:
    """The record the lock is held for, for whoever finds it held."""
    with checkout_lock(kind, receipt["id"]):
        pass


def _record_return(receipt: dict, back: dict) -> None:
    """Copy what :func:`_return_to` did into the receipt, with what the owner must run."""
    if back["deps"] is not None:
        receipt["dependencies_restored"] = back["deps"]
    if back["remaining"]:
        receipt["packages_left_installed"] = back["remaining"]
    if back["deps"] is False:
        receipt["action_needed"] = (f"{_DEPS_WORDS}: with Nerva stopped, run "
                                    f"`{_reinstall_command()}`, then start Nerva")


def _restore_stash(receipt: dict, log) -> bool:
    """Replay only the stash created for this receipt, on its exact original clean base.

    Keep the stash object in refs/stash on success and refusal so the owner can inspect it.
    Git's own collision checks still apply; this guard prevents a clean patch from being
    replayed on a different commit or over changes made after the stash was captured.
    """
    stash = receipt.get("stash")
    if stash is None:
        return True
    display_stash = stash[:12] if isinstance(stash, str) and _HEX_SHA.fullmatch(stash) else "invalid stash id"
    baseline = receipt.get("stash_parent")
    if not isinstance(stash, str) or not _HEX_SHA.fullmatch(stash):
        reason = "invalid recorded stash id"
    elif not isinstance(baseline, str) or not _HEX_SHA.fullmatch(baseline):
        reason = "missing or invalid original commit"
    elif baseline != receipt.get("from") or not isinstance(receipt.get("from"), str) or not _HEX_SHA.fullmatch(receipt["from"]):
        reason = "stash does not match the receipt's original commit"
    elif head() != baseline:
        reason = "checkout is no longer on the original commit"
    elif _tree_clean_for_stash_restore() is not True and not _only_known_untracked(receipt):
        reason = "working tree is not clean or Git status could not be read"
    elif _rev(f"{stash}^1") != baseline:
        reason = "stash first parent does not match the original commit"
    else:
        reason = None
    if reason:
        receipt["stash_restored"] = False
        receipt["action_needed"] = _join_needed(
            receipt.get("action_needed"),
            f"stashed owner changes were not automatically restored ({reason}); inspect {display_stash} "
            "and restore it only after returning to the original commit")
        log(f"stashed changes NOT re-applied ({reason}); {display_stash} was retained")
        return False
    code, _, err = _git("stash", "apply", "--index", stash)
    receipt["stash_restored"] = code == 0
    if code == 0:
        log(f"stashed changes re-applied (stash {display_stash}; stash retained)")
        return True
    receipt["action_needed"] = _join_needed(
        receipt.get("action_needed"),
        f"stashed owner changes could not be automatically restored; inspect {display_stash} "
        "and restore it only after returning to the original commit")
    log(f"stashed changes NOT re-applied: {err[-200:]} ({display_stash} was retained)")
    return False


def _merge(payload: dict, receipt: dict, log) -> str | None:
    """Fast-forward the checkout to the target; the reason when it did not. A git that ended in
    the middle (a full disk, its time limit) has written some of the files: they go back."""
    receipt["merge_started"] = True
    _save_current(receipt)
    code, _, err = _git("merge", "--ff-only", "--no-edit", "--no-verify-signatures", payload["to"], timeout=300,
                        noted=receipt)
    if code == 0:
        return None
    log(f"fast-forward failed: {err[-300:]}")
    if _dirty() is not False:                  # it was clean a moment ago: these are git's own
        _clear_git_locks(receipt, log, _process(os.getpid()))
        if _files_back(payload["from"], payload["to"], log):
            return "git_reset_failed"
    return "fast_forward_failed"


def _run_pipeline(payload: dict, approved_by: str, task_id: Any, action_record: dict | None, **kw: Any) -> dict:
    """:func:`_update_steps` with the checkout held (H013); an update that finds it held by
    another process ends ``refused`` and has changed nothing."""
    with ExitStack() as held:
        return _update_steps(payload, approved_by, task_id, action_record, **kw, refused=_take_checkout(held, "update", new=True))


def _take_checkout(held: ExitStack, kind: str, receipt_id: str | None = None, *,
                   new: bool = False) -> UpdateRefused | None:
    """Take :func:`checkout_lock` until *held* ends, or say what keeps this work from it."""
    try:
        held.enter_context(checkout_lock(kind, receipt_id))
        if new:
            _refuse_on_top()
    except UpdateRefused as exc:
        return exc
    return None


def _refused_by_lock(receipt: dict, log, exc: UpdateRefused) -> dict:
    log(f"nothing changed: {exc.detail or exc.code}")
    return _close_current(receipt, "refused", reason=exc.code, detail=exc.detail)


def _update_steps(payload: dict, approved_by: str, task_id: Any, action_record: dict | None,
                  *, effect_check=None, kill_switch: Any = None,
                  offline: Callable[[dict, Any], dict] | None = None, refused: UpdateRefused | None = None) -> dict:
    """``offline`` is the end of an update no hub runs (:mod:`hub_update_repair`): instead of
    asking for a restart it gets the receipt and the log."""
    receipt: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12], "kind": "update", "from": payload["from"], "to": payload["to"],
        "target_ref": payload.get("target_ref"), "tag": payload.get("tag"),
        "from_version": payload.get("from_version"), "to_version": payload.get("to_version"),
        "signer": payload.get("signer"), "dependencies_changed": bool(payload.get("dependencies_changed")),
        "migrations": bool(payload.get("migrations")), "dirty_policy": payload.get("dirty_policy"),
        "approved_by": approved_by, "task_id": task_id, "started_at": time.time(), "boots": 0,
        "action_id": (action_record or {}).get("id"), "stash": None, "backup": None,
        # what the next start needs to know when this process is gone in the middle (H624)
        "runner": _process(os.getpid()), "branch": _branch(), "stashing": False, "merge_started": False}
    log = _Logger(action_record, receipt, _SAY["to"])

    def trusted() -> dict:
        return verify_target(payload["to"], payload.get("tag")) if offline is None else _trusted_here(payload)

    def authority_lost() -> str | None:
        """Why the next effect may not happen, or None. The signed task's own authority
        first (absent for legacy/off-mode and direct local callers), then the stops (H084)."""
        if effect_check is not None:
            try:
                if effect_check() is not True:
                    return "authority_changed"
            except Exception:  # noqa: BLE001 — an unreadable live authority is a refusal
                return "authority_changed"
        return hub_update.restart_halt(kill_switch)

    def refuse_after_merge(lost: str, *, dependencies_attempted: bool) -> dict:
        # Also under a stop: the checkout must not stay ahead of the code this hub runs.
        log(f"update no longer allowed after the fast-forward ({lost}): returning to the previous commit")
        back = _return_to(payload["from"], log, reinstall=dependencies_attempted, leaving=payload["to"])
        _record_return(receipt, back)
        _restore_stash(receipt, log)
        if not back["git"] or back["deps"] is False:
            return _close_current(receipt, "rollback_incomplete", reason=lost,
                                  rollback_problem=back["reason"])
        return _close_current(receipt, "refused", reason=lost)

    _phase(receipt, "started")
    if refused is not None:
        return _refused_by_lock(receipt, log, refused)
    _name_in_lock("update", receipt)
    if current():
        return _close_current(receipt, "refused", reason="update_in_progress")
    if lost := authority_lost():
        return _close_current(receipt, "refused", reason=lost)
    # 1. re-check what the card showed, just before acting
    if head() != payload["from"]:
        return _close_current(receipt, "refused", reason="head_moved")
    if _rev(payload["to"]) != payload["to"]:
        return _close_current(receipt, "refused", reason="target_unknown")
    verdict = trusted()
    if not verdict["trusted"]:
        log(f"target refused: {verdict.get('reason')}")
        return _close_current(receipt, "refused", reason="untrusted_target")
    log(f"target {payload['to'][:12]} trusted ({verdict.get('how')} {verdict.get('signer') or ''})".rstrip())
    dirty = _dirty()
    if dirty and payload.get("dirty_policy") != "stash":
        return _close_current(receipt, "refused", reason="dirty_tree")
    if dirty is None:
        return _close_current(receipt, "refused", reason="git_status_failed")
    _save_current(receipt)
    # 2. a fresh verified backup, immediately before
    try:
        made = _backup(log, f"pre-update {payload['to'][:12]}")
    except Exception as exc:  # noqa: BLE001 — no backup, no update
        log(f"backup failed: {type(exc).__name__}: {exc}")
        return _close_current(receipt, "failed", reason="backup_failed")
    receipt["backup"] = made["name"]
    if not made["ok"]:
        return _close_current(receipt, "failed", reason="backup_failed_verify")
    _phase(receipt, "backed_up")
    # 3. the receipt, before the checkout moves
    _save_current(receipt)
    if lost := authority_lost():
        return _close_current(receipt, "refused", reason=lost)
    if dirty:
        prior_stash = _rev("stash@{0}")
        receipt.update(stashing=True, untracked=(_untracked() or (None,))[0])
        _save_current(receipt)
        code, _, err = _git("stash", "push", "--message", f"nerva-update-{receipt['id']}",
                            cfg=("user.name=Nerva", "user.email=nerva@localhost"), noted=receipt)
        stash = _rev("stash@{0}") if code == 0 else None
        if stash is None or stash == prior_stash:
            log(f"could not stash the uncommitted changes: {err[-200:]}")
            receipt["action_needed"] = _join_needed(
                receipt.get("action_needed"),
                "the working tree changed while its stash was being created; inspect it and preserve any owner changes")
            return _close_current(receipt, "failed", reason="stash_failed")
        stash_parent = _rev(f"{stash}^1")
        if stash_parent != payload["from"]:
            receipt["stash"] = stash
            receipt["action_needed"] = _join_needed(
                receipt.get("action_needed"),
                f"the captured stash {stash[:12]} has an unexpected base; inspect it before restoring")
            return _close_current(receipt, "failed", reason="stash_identity_mismatch")
        receipt["stash"] = stash
        receipt["stash_parent"] = stash_parent
        _save_current(receipt)
        log(f"uncommitted changes stashed as {stash[:12]}")
    # 4. The backup and (when allowed) stash took time. Trust can change during
    # either one, so verify the exact target against the *current* trust again.
    # Signature verification itself may take time; the final HEAD/tree fence
    # stays below it, immediately before the fast-forward.
    try:
        verdict = trusted()
    except Exception:
        log("target trust could not be rechecked after the backup: nothing applied")
        _restore_stash(receipt, log)
        return _close_current(receipt, "refused", reason="trust_check_failed")
    if not isinstance(verdict, dict) or verdict.get("trusted") is not True:
        log("target no longer trusted after the backup: nothing applied")
        _restore_stash(receipt, log)
        return _close_current(receipt, "refused", reason="untrusted_target")
    if lost := authority_lost():
        _restore_stash(receipt, log)
        return _close_current(receipt, "refused", reason=lost)
    # Fast-forward only to that verified sha. Re-read HEAD and the tree after
    # the trust check, so a slow signature verifier cannot stale this fence.
    moved = None
    if head() != payload["from"]:
        moved = "head_moved"
    elif _dirty() is not False:
        moved = "tree_changed"
    if moved:
        log(f"the checkout changed while the backup ran ({moved}): nothing applied")
        _restore_stash(receipt, log)
        return _close_current(receipt, "refused", reason=moved)
    if problem := _merge(payload, receipt, log):
        _restore_stash(receipt, log)
        if problem == "git_reset_failed":
            return _close_current(receipt, "rollback_incomplete", reason="fast_forward_failed",
                                  rollback_problem=problem)
        return _close_current(receipt, "failed", reason=problem)
    _phase(receipt, "fast_forwarded")
    log(f"checkout fast-forwarded {payload['from'][:12]} → {payload['to'][:12]}")
    _save_current(receipt)
    # 5. pinned dependencies
    if lost := authority_lost():
        return refuse_after_merge(lost, dependencies_attempted=False)
    if receipt["dependencies_changed"]:
        if not install_dependencies(log):
            log("dependency install failed: returning to the previous commit")
            back = _return_to(payload["from"], log, reinstall=True, leaving=payload["to"], cut_off=True)
            _record_return(receipt, back)
            _restore_stash(receipt, log)
            if not back["git"] or back["deps"] is False:
                return _close_current(receipt, "rollback_incomplete", reason="dependency_install_failed",
                                      rollback_problem=back["reason"])
            return _close_current(receipt, "failed", reason="dependency_install_failed")
        _phase(receipt, "dependencies_installed")
        _save_current(receipt)
    if lost := authority_lost():
        return refuse_after_merge(lost, dependencies_attempted=receipt["dependencies_changed"])
    if not receipt["dependencies_changed"]:
        _anchor_macos_venv(log)
    log("schema migrations run as each store opens in the restarted hub"
        + (" (this update changes files that may migrate)" if receipt["migrations"] else ""))
    # 6. restart; the restarted hub verifies itself (on_boot)
    _phase(receipt, "restarting")
    _note_restart(receipt, "nerva" if offline is None else "owner")
    _save_current(receipt)
    _append_receipt({**receipt, "result": None})
    if offline is not None:
        return offline(receipt, log)
    from agents.core import hub_restart

    if lost := authority_lost():
        return refuse_after_merge(lost, dependencies_attempted=receipt["dependencies_changed"])
    if not hub_restart.request(f"update to {payload['to'][:12]}"):
        log("this hub cannot restart itself: returning to the previous commit")
        back = _return_to(payload["from"], log, reinstall=receipt["dependencies_changed"], leaving=payload["to"])
        _record_return(receipt, back)
        _restore_stash(receipt, log)
        if not back["git"] or back["deps"] is False:
            return _close_current(receipt, "rollback_incomplete", reason="restart_unavailable",
                                  rollback_problem=back["reason"])
        return _close_current(receipt, "failed", reason="restart_unavailable")
    log("restart requested; the restarted hub checks /readyz and its version, and rolls back if not")
    return receipt


# ── an update that was cut off ─────────────────────────────────────────────────

HELPER_WAIT_S = 30.0
LOCK_WAIT_S = 5.0
_RESTART_WORDS = "restart Nerva the way it was started"
_DEPS_WORDS = "the previous dependency lock did not reinstall"


def _branch() -> str | None:
    """The branch the checkout is on, from git's own file; None when it is on none."""
    folder = hub_update._git_dir()
    try:
        text = (folder / "HEAD").read_text(encoding="utf-8").strip() if folder else ""
    except (OSError, UnicodeDecodeError):
        return None
    return text.removeprefix("ref: refs/heads/") if text.startswith("ref: refs/heads/") else None


def cut_off(receipt: dict | None) -> bool:
    """Whether the update or rollback on record was in the middle of its work. Asked where no
    process can be doing that work: at the start of a hub, and offline; see :func:`_worker`."""
    return bool(receipt) and update_repair.is_cut_off(receipt)


def _worker(receipt: dict) -> int | None:
    """The process that is doing the update on record right now, or None."""
    if _running(receipt.get("runner")):
        return receipt["runner"]["pid"]
    if "runner" not in receipt:      # written by a release that did not name its process
        from agents.core import install_identity

        if install_identity.hub_lock_held_elsewhere():
            return -1
    return None


def _end_helper(receipt: dict, log) -> bool:
    """The git or pip of the process that is gone may still run: let it finish, then end it.
    True when nothing works in the checkout or the environment any more."""
    mark, until = receipt.get("helper"), time.monotonic() + HELPER_WAIT_S
    if not _running(mark):
        receipt.pop("helper", None)
        return True
    log(f"waiting for process {mark['pid']}, which the update started")
    while _running(mark) and time.monotonic() < until:
        time.sleep(0.2)
    if _running(mark) and mark.get("start"):          # the same process, by its start time
        try:
            os.kill(mark["pid"], signal.SIGTERM)
        except OSError as exc:
            log(f"process {mark['pid']} could not be ended ({type(exc).__name__})")
        until = time.monotonic() + LOCK_WAIT_S
        while _running(mark) and time.monotonic() < until:
            time.sleep(0.1)
    if _running(mark):
        return False
    receipt.pop("helper", None)
    return True


def _clear_git_locks(receipt: dict, log, helper: Any) -> str | None:
    """:func:`update_repair.clear_git_locks` for the update of this record."""
    return update_repair.clear_git_locks(hub_update.repo_root(), helper, receipt.get("branch"), _raw_git, log,
                                         LOCK_WAIT_S)


def _give_back_stash(receipt: dict, log) -> None:
    """The owner's uncommitted changes, wherever the update was stopped: before git had set them
    aside (they are still in the files), in the middle of that, or after it."""
    if receipt.get("stash") is None and receipt.get("stashing"):
        code, out, _ = _git("stash", "list", "--format=%H%x1f%gs")
        if code != 0:
            receipt["action_needed"] = _join_needed(
                receipt.get("action_needed"),
                f"look in `git stash list` for nerva-update-{receipt['id']}: your changes to the code may be there")
        for line in out.splitlines() if code == 0 else ():
            sha, _sep, said = line.partition("\x1f")
            if said.endswith(f"nerva-update-{receipt['id']}") and _HEX_SHA.fullmatch(sha):
                receipt.update(stash=sha, stash_parent=_rev(f"{sha}^1"))
                break
    stash = receipt.get("stash")
    if stash is None or receipt.get("stash_restored") is True:
        return
    if isinstance(stash, str) and _HEX_SHA.fullmatch(stash) and head() == receipt.get("from") \
            and receipt.get("stash_parent") == receipt.get("from"):
        update_repair.put_back(hub_update.repo_root(), receipt["from"], stash, _raw_git)
    _restore_stash(receipt, log)


def _blocked(receipt: dict, log, problem: str) -> dict:
    receipt["recovered"] = "blocked"
    receipt["action_needed"] = f"{problem}, then run `nerva update repair` with Nerva stopped"
    log(f"not put right yet: {problem}")
    logger.error("update %s was cut off and is not put right yet: %s", receipt["id"], receipt["action_needed"])
    _save_current(receipt)
    return receipt


_FILES_BLOCKED = "git could not put the files back (see the log): make room on the disk or close what holds them"


def recover_cut_off(receipt: dict) -> dict:
    """Finish an update or rollback whose process is gone (H624): an update goes back to the
    version before it, a rollback goes on. The receipt says at which step it was cut off.

    Its phase is then ``rolled_back_restarting`` (files, packages and, where the new code had run,
    the data are on the previous version and that one has to start), or as it was with
    ``recovered`` set: nothing of the checkout had changed
    (``unchanged``), the owner has moved it since (``left_alone``), or something still works in
    it or git could not do it (``blocked``, and the next start tries again)."""
    with checkout_lock("rollback", receipt["id"]):
        return _recover_steps(receipt)


def _recover_steps(receipt: dict) -> dict:
    log = _logger_for(receipt)
    step = receipt.setdefault("interrupted_at", update_repair.step_of(receipt))
    kind = receipt["kind"]
    if receipt.pop("recovered", None) is None:
        log(f"the {kind} was cut off while {step}")
    going, leaving = (receipt["from"], receipt["to"]) if kind == "update" else (receipt["to"], receipt["from"])
    helper = receipt.get("helper")
    blocked = None if _end_helper(receipt, log) else "a program the update started still runs"
    if blocked is None and (lock := _clear_git_locks(receipt, log, helper)):
        blocked = f"another git command holds {lock}; when none runs, delete that file"
    if blocked:
        if helper is not None:
            receipt["helper"] = helper            # the next try needs to know it too
        return _blocked(receipt, log, blocked)
    receipt.pop("action_needed", None)
    now = head()
    if now is None:
        return _blocked(receipt, log, "git does not answer in the checkout")
    if now not in (going, leaving) or ("branch" in receipt and _branch() != receipt["branch"]):
        receipt["recovered"] = "left_alone"
        receipt["action_needed"] = "the checkout was moved after the update was cut off, so it was left as it is"
        if receipt.get("stash") or receipt.get("stashing"):
            receipt["action_needed"] += ("; your uncommitted changes from before the update are in `git stash "
                                         f"list` as nerva-update-{receipt['id']}")
        log(receipt["action_needed"])
        _save_current(receipt)
        return receipt
    if kind == "update" and receipt["phase"] in ("started", "backed_up") \
            and receipt.get("merge_started") is False and now == going:
        receipt["recovered"] = "unchanged"
        _give_back_stash(receipt, log)
        log("no file of Nerva had changed")
        _save_current(receipt)
        return receipt
    if kind == "update":
        if receipt["phase"] != "rolling_back":
            # the previous version wrote the data all along: nothing in it to restore
            receipt["never_served"] = not receipt.get("boots")
            receipt["pip_ran"] = receipt["phase"] in ("fast_forwarded", "dependencies_installed")
        return _auto_rollback(receipt, f"cut off while {step}", restart=False, was_cut_off=True)
    _phase(receipt, "rolling_back")
    _save_current(receipt)
    return _finish_rollback(receipt, log, restart=False, kill_switch=None, was_cut_off=True)


def _drop_needed(receipt: dict, words: str) -> None:
    """Take one thing that has been done out of what the owner was asked to do."""
    left = [part for part in str(receipt.get("action_needed") or "").split("; ") if part and not part.startswith(words)]
    if left:
        receipt["action_needed"] = "; ".join(left)
    else:
        receipt.pop("action_needed", None)


def settle_offline(receipt: dict) -> dict:
    """Close a recovered record without a hub, when nothing in it waits for the next start: a
    data restore is applied by that start, and only it can say that it was."""
    if receipt.get("recovered") in ("unchanged", "left_alone"):
        return _close_current(receipt, "failed", reason="interrupted")
    if receipt.get("phase") != "rolled_back_restarting" or _data_wanted(receipt):
        return receipt
    result, problem = _rollback_result(receipt, head())
    _drop_needed(receipt, _RESTART_WORDS)
    return _close_current(receipt, result, **({"rollback_problem": problem} if problem else {}))


def _data_wanted(receipt: dict) -> bool:
    """Whether going back includes the data from before the update: only when the owner chose it,
    or when the new version ran on the data and may have changed how it is kept."""
    if receipt.get("kind") == "rollback":
        return bool(receipt.get("restore_data"))
    return bool(receipt.get("migrations")) and receipt.get("never_served") is not True


#: H084 — what the owner reads when a stop holds an update, a rollback or its restart.
STOP_WORDS = {
    "estop_engaged": "the emergency stop is engaged: lift it (/resume in chat, `nerva estop resume`)",
    "kill_switch_engaged": ("the kill switch holds every agent or the owner's actions: resume in "
                            "Trust › Emergency stop"),
}
_OFFLINE_WAY = "with no hub running, `nerva update rollback --offline --yes` works under the stop"


def _refuse_under_stop(orch: Any) -> None:
    """H084: a new update or rollback request queues no card while a stop is engaged."""
    held = hub_update.restart_halt(getattr(orch, "kill_switch", None))
    if held is not None:
        raise UpdateRefused(held, f"{STOP_WORDS[held]}, then ask again; {_OFFLINE_WAY}")


def _automatic_halt() -> str | None:
    """The stop that holds the automatic rollback, or None (H084). Nobody approved it, so it
    waits when either the running hub's kill switch (a halt it could not write to its file is
    only there) or the file (a damaged one, which the live switch loaded as no halt) says so."""
    from agents.core.app_state import get_orch

    live = getattr(get_orch(), "kill_switch", None)
    held = hub_update.restart_halt(live) if live is not None else None
    return held or hub_update.restart_halt()


def _hold_rollback(receipt: dict, held: str, reason: str) -> None:
    """H084: an automatic rollback that a stop holds. Nothing moves; the receipt stays in
    flight and says so once per stop, so the check goes on and the next one can act."""
    if receipt.get("rollback_held") == held:
        return
    receipt["rollback_held"] = held
    receipt["rollback_reason"] = reason
    _logger_for(receipt)(f"automatic rollback held ({held}): {reason}")
    _save_current(receipt)
    logger.error("update %s: automatic rollback held (%s): %s — %s; %s", receipt["id"], held, reason,
                 STOP_WORDS[held], _OFFLINE_WAY)


def held_here(task: Any = None) -> str | None:
    """An update (or rollback) is applied only by the hub, the process that can restart itself."""
    from agents.core import hub_restart

    try:
        return None if hub_restart.available() else "hub_applies_update"
    except Exception:  # noqa: BLE001 — an unknown host role cannot apply an update
        return "hub_applies_update"


def _decision_ok(task: Any) -> str | None:
    decision = str(getattr(task, "decision", "") or "").strip().lower()
    return None if decision in ("accept", "approve") else "edit_not_supported"


def _update_effect_check(task: Any, orch: Any, recorded: dict, *, bound_worker: Any,
                         bound_queue: Any):
    """Recheck a signed human task and live Kernel floors after slow update work.

    The worker's one-use dispatch permit is consumed before this handler runs.
    Queue validation here is non-consuming and remains bound to that exact
    RUNNING snapshot. An initially enforced task cannot downgrade to off mode.
    """
    worker, queue = bound_worker, bound_queue
    signed_task = any(
        getattr(task, field, None) not in (None, "", {})
        for field in ("mediation_enqueue_id", "mediation_scope", "mediation_receipt",
                      "mediation_task_sha256", "mediation_execution_id")
    )
    if not signed_task and (queue is None or getattr(queue, "mediation_mode", None) == "off"):
        # Existing local/off-mode approval path has no signed queue evidence,
        # but it still needs the same unmediated runtime and a live hub at every
        # late physical-effect fence. A newly enforced/replaced queue cannot
        # inherit authority from this earlier unsigned approval.
        def local_current() -> bool:
            try:
                return (getattr(orch, "autonomy", None) is worker
                        and getattr(worker, "queue", None) is queue
                        and getattr(orch, "autonomy_queue", queue) is queue
                        and (queue is None or queue.mediation_mode == "off")
                        and held_here(task) is None)
            except Exception:
                return False

        return local_current
    if queue is None or getattr(queue, "mediation_mode", None) != "enforce":
        return lambda: False
    from agents.core.autonomy import irreversible
    from agents.core.kernel import Action, Verdict, kernel_enabled

    try:
        fingerprint = queue.execution_fingerprint(task)
        action = Action(kind=task.kind, agent=task.agent, title=task.title,
                        payload={**task.payload, "approved_task_id": task.id},
                        scope=task.mediation_scope or "global", origin=task.origin)
        policy = worker.policy
    except Exception:
        return lambda: False

    def queued_current() -> bool:
        try:
            if (not kernel_enabled() or getattr(orch, "autonomy", None) is not worker
                    or getattr(worker, "queue", None) is not queue
                    or (getattr(orch, "autonomy_queue", queue) is not queue)
                    or worker.policy is not policy or queue.mediation_mode != "enforce"
                    or task.kind != APPROVAL_KIND or task.agent != "owner"
                    or task.status != "running" or task.decision not in ("accept", "approve")
                    or str(task.decided_by or "").strip().lower() in irreversible.MACHINE_DECIDERS
                    or not fingerprint or held_here(task)
                    or any(task.payload.get(key) != recorded.get(key) for key in _APPLY_KEYS)
                    or worker._halted() or worker._halted(task.agent)
                    or (task.mediation_scope and worker._halted(task.mediation_scope))):
                return False
            return queue.validate_mediated_execution(task, fingerprint) is True
        except Exception:  # noqa: BLE001 — no authority inferred from a broken provider
            return False

    def effect_current() -> bool:
        if not queued_current():
            return False
        decision = worker.kernel_dispatch_current(
            action, approval_check=lambda actual: actual == action and queued_current())
        return decision.verdict is Verdict.GRANT and queued_current()

    return effect_current


async def apply_approved(task: Any, orch: Any) -> dict:
    """A person accepted a card of one of :data:`KINDS`: do exactly what it showed, once."""
    import asyncio

    bound_worker = getattr(orch, "autonomy", None)
    bound_queue = getattr(bound_worker, "queue", None)
    kind = str(getattr(task, "kind", "") or "")
    refused = _decision_ok(task)
    if refused:
        return {"status": "refused", "reason": refused}
    approved_by = str(getattr(task, "decided_by", "") or "owner")
    task_id = getattr(task, "id", None)
    if kind == TRUST_KIND:
        payload, why = _take_card(TRUST_KIND, task, ("operation", "trust", "trust_sha256"))
        if payload is None:
            return {"status": "refused", "reason": why}
        try:
            await asyncio.to_thread(_write_trust, _trust_of_card(payload["trust"]), approved_by, task_id)
        except UpdateRefused as exc:
            return {"status": "refused", "reason": exc.code}
        _audit(orch, approved_by, "hub.update.trust_set", f"trust for updates pinned ({payload['trust']['mode']})",
               {"mode": payload["trust"]["mode"], "task_id": task_id})
        return {"status": "ok", "kind": TRUST_KIND, "mode": payload["trust"]["mode"]}
    if kind == CHANNEL_KIND:
        payload, why = _take_card(CHANNEL_KIND, task, ("operation", "remote", "branch"))
        if payload is None:
            return {"status": "refused", "reason": why}
        try:
            label = await asyncio.to_thread(_write_channel, payload, approved_by, task_id)
        except OSError as exc:
            logger.error("the update channel could not be written: %s", exc)
            return {"status": "failed", "reason": "channel_not_written"}
        _audit(orch, approved_by, "hub.update.channel_set", f"updates come from {label}",
               {"channel": label, "task_id": task_id})
        return {"status": "ok", "kind": CHANNEL_KIND, "channel": label}
    if held_here(task):
        return {"status": "refused", "reason": "hub_applies_update"}
    if kind == APPROVAL_KIND:
        payload, why = _take_card(APPROVAL_KIND, task, _APPLY_KEYS)
        if payload is None:
            return {"status": "refused", "reason": why}
        if current():
            return {"status": "refused", "reason": "update_in_progress"}
        record = hub_update._new_action("update")
        if record is None:
            return {"status": "refused", "reason": "action_running"}
        effect_check = _update_effect_check(task, orch, payload, bound_worker=bound_worker,
                                            bound_queue=bound_queue)
        with hub_update.ends_on_error(record):
            receipt = await asyncio.to_thread(_run_pipeline, payload, approved_by, task_id, record,
                                              effect_check=effect_check,
                                              kill_switch=getattr(orch, "kill_switch", None))
        result = receipt.get("result")
        if result is None:
            record["crossing"] = True   # the receipt carries it into the hub that starts next
        hub_update._finish(record, "ok" if result is None else "failed", {"receipt": receipt["id"], "result": result})
        _audit(orch, approved_by, "hub.update.apply", f"update {payload['from'][:12]} → {payload['to'][:12]}: "
               f"{result or 'restarting'}", {"receipt": receipt["id"], "result": result, "task_id": task_id,
                                            "from": payload["from"], "to": payload["to"]})
        if result is None:
            return {"status": "ok", "kind": APPROVAL_KIND, "receipt": receipt["id"], "restart": "requested"}
        return {"status": "refused" if result == "refused" else "failed", "reason": receipt.get("reason"),
                "result": result, "receipt": receipt["id"]}
    if kind == ROLLBACK_KIND:
        payload, why = _take_card(ROLLBACK_KIND, task, _ROLLBACK_KEYS)
        if payload is None:
            return {"status": "refused", "reason": why}
        record = hub_update._new_action("rollback")
        if record is None:
            return {"status": "refused", "reason": "action_running"}
        with hub_update.ends_on_error(record):
            receipt = await asyncio.to_thread(_rollback_command, payload, approved_by, task_id, record,
                                              kill_switch=getattr(orch, "kill_switch", None))
        result = receipt.get("result")
        if result is None and receipt.get("restart") == "requested":
            record["crossing"] = True
        hub_update._finish(record, "ok" if result is None else "failed", {"receipt": receipt["id"], "result": result})
        _audit(orch, approved_by, "hub.update.rollback", f"rollback to {payload['to'][:12]}: {result or 'restarting'}",
               {"receipt": receipt["id"], "result": result, "task_id": task_id,
                "from": payload["from"], "to": payload["to"]})
        if result is None:
            return {"status": "ok", "kind": ROLLBACK_KIND, "receipt": receipt["id"],
                    "restart": receipt.get("restart") or "manual"}
        return {"status": "refused" if result == "refused" else "failed", "reason": receipt.get("reason"),
                "receipt": receipt["id"]}
    return {"status": "refused", "reason": "unknown_kind"}


# ── after the restart ──────────────────────────────────────────────────────────

def _probe_url() -> str:
    from agents.core.env_config import env_int, env_str

    host = env_str("JARVIS_HOST", "127.0.0.1").strip() or "127.0.0.1"
    host = {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}.get(host, host)  # nosec B104
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{env_int('JARVIS_PORT', 8080)}/readyz"


def http_probe() -> dict:
    """What the restarted hub serves: ``/readyz`` on its own bind address, its version and the
    commit this process booted from."""
    from agents import __version__

    ready = False
    try:
        # loopback: never through a proxy the environment names (HTTP_PROXY and friends)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(_probe_url(), timeout=3) as resp:  # nosec B310 - loopback, fixed path
            ready = resp.status == 200 and bool(json.loads(resp.read(65536) or b"{}").get("ready"))
    except Exception:  # noqa: BLE001 — not answering yet is "not ready", never a crash
        ready = False
    return {"ready": ready, "version": __version__, "commit": _BOOT["commit"]}


def verify_seconds() -> int:
    from agents.core.env_config import env_int

    return max(10, env_int("JARVIS_UPDATE_VERIFY_SECONDS", 180))


def max_boots() -> int:
    from agents.core.env_config import env_int

    return max(1, env_int("JARVIS_UPDATE_MAX_BOOTS", 3))


def verify_after_restart(probe=None, *, deadline: float | None = None, poll: float = VERIFY_POLL_S,
                         sleep=time.sleep, restart: bool = True) -> dict | None:
    """In the restarted hub: check it serves the target; roll back when it does not.

    H084: the rollback moves the checkout, may reinstall packages and restarts the hub, so
    it waits while a stop is engaged (:func:`_automatic_halt`). The check goes on
    meanwhile: a hub that becomes ready is verified, one that still fails when the stop is
    lifted is rolled back then."""
    with _STATE_LOCK:
        receipt = current()
        if not receipt or receipt.get("kind") != "update" or receipt.get("phase") not in ("restarting", "verifying"):
            return None
        _phase(receipt, "verifying")
        _save_current(receipt)
    probe = probe or http_probe
    end = time.monotonic() + (verify_seconds() if deadline is None else deadline)
    seen: dict = {}
    waiting = None
    while True:
        try:
            seen = probe() or {}
        except Exception:  # noqa: BLE001
            seen = {}
        problems = []
        if not seen.get("ready"):
            problems.append("/readyz did not answer ready")
        if seen.get("commit") != receipt["to"]:
            problems.append(f"booted from {str(seen.get('commit'))[:12]}, not {receipt['to'][:12]}")
        if receipt.get("to_version") and seen.get("version") != receipt["to_version"]:
            problems.append(f"serves version {seen.get('version')}, not {receipt['to_version']}")
        if not problems:
            _logger_for(receipt)(f"verified: ready, version {seen.get('version')}, commit {receipt['to'][:12]}")
            logger.warning("update %s verified", receipt["id"])
            if receipt.pop("rollback_held", None):
                receipt.pop("rollback_reason", None)
            if receipt.get("stash"):
                receipt["action_needed"] = (
                    f"`git stash apply {str(receipt['stash'])[:12]}` brings back your changes to the code, "
                    "which are set aside in git since before this version")
            if isinstance(receipt.get("restart_evidence"), dict):
                receipt["restart_evidence"]["ready_at"] = time.time()
            return _audit_end(_close_current(receipt, "verified", verified_at=time.time()))
        reason = "; ".join(problems)
        if time.monotonic() >= end:
            held = _automatic_halt()
            if held is not None:
                _hold_rollback(receipt, held, reason)
            else:
                with ExitStack() as mine:
                    busy = _take_checkout(mine, "rollback", receipt["id"])
                    if busy is None:
                        logger.error("update %s failed its post-restart check: %s — rolling back", receipt["id"], reason)
                        _logger_for(receipt)(f"post-restart check failed: {reason}")
                        _audit_end(receipt, f"failed its check ({reason}): going back")
                        return _auto_rollback(receipt, reason, restart=restart)
                if busy.detail != waiting:         # another process moves these files: after it
                    waiting = busy.detail
                    _logger_for(receipt)(f"automatic rollback waits: {busy.detail or busy.code}")
        sleep(poll)


#: The hub's key could not be read when a repair began (H695).
_KEYS = {"unread": False}


def load_keys() -> None:
    """The hub's own key, for a data restore with no hub running: it may live only in its .env (H253)."""
    from agents.core import backup, env_provenance

    for problem in backup.load_hub_keys():
        logger.warning("%s", problem)
    _KEYS["unread"] = env_provenance._HUB_LOADED is None


def _stage_data_restore(receipt: dict, log, restart_planned: str) -> tuple[bool, dict | None]:
    from agents.core import backup
    from agents.core.secrets import SecretStoreError

    name = receipt.get("backup")
    if not name:
        log("no pre-update backup recorded: data left as it is")
        return False, None
    if _KEYS["unread"]:                  # the packages are back, and with them what reads the .env files
        load_keys()
    try:
        staged = backup.stage_restore(name, requested_by=str(receipt.get("approved_by") or "update"),
                                      task_id=receipt.get("task_id") if isinstance(receipt.get("task_id"), int) else None,
                                      restart=restart_planned)
    except (SecretStoreError, OSError, ValueError) as exc:
        # The checkout has moved already: finish the rollback and say what is left to do.
        log(f"pre-update backup {name} NOT staged: it could not be read ({exc})")
        return False, None
    log(f"pre-update backup {name} {'staged for restore at the next start' if staged.get('ok') else 'NOT staged: ' + str(staged.get('problem'))}")
    is_staged = staged.get("ok") is True
    identity = {key: staged.get(key) for key in ("name", "staged_at", "sha256")}
    if (not isinstance(identity["name"], str) or not identity["name"]
            or not isinstance(identity["staged_at"], str) or not identity["staged_at"]
            or not isinstance(identity["sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", identity["sha256"]) is None):
        identity = None
    if is_staged and identity is None:
        log("the restore was staged but its exact stage identity is unavailable; completion cannot be confirmed")
    return is_staged, identity


def _record_data_restore_stage(receipt: dict, log, restart_planned: str) -> None:
    """Record staging separately; data is restored only after the next boot proves it."""
    staged, identity = _stage_data_restore(receipt, log, restart_planned)
    receipt["data_restore_staged"] = staged
    receipt["data_restore_stage"] = identity  # private correlation; omitted by _public
    receipt["data_restored"] = False
    if not staged:
        receipt["action_needed"] = _join_needed(
            receipt.get("action_needed"),
            f"the pre-update backup {receipt.get('backup')} was not staged: restore it (`nerva backup restore`)")
    elif identity is None:
        receipt["action_needed"] = _join_needed(
            receipt.get("action_needed"),
            "the pre-update restore was staged but its completion cannot be correlated; verify the backup restore")


def _can_restart_itself() -> bool:
    from agents.core import hub_restart

    return hub_restart.available()


def _finish_moved_back(receipt: dict, log, planned: str, halt: Callable[[], str | None]) -> dict:
    """The checkout is back on the previous commit: ask for the restart that runs it, or
    say that the owner has to. A stop engaged meanwhile (*halt* reads it) holds this hub's own
    restart (H084); the packages and the data stage are finished all the same, because old
    code on new packages is worse than a finished rollback that waits for its restart."""
    receipt["restart"] = "manual"
    _note_restart(receipt, "owner")
    if planned == "self":
        from agents.core import hub_restart

        held = halt()
        if held is None:                 # before the request: this hub may stop at once after it
            _note_restart(receipt, "nerva")
            receipt["restart"] = "requested"
            _save_current(receipt)
        if held is None and hub_restart.request("update rollback"):
            log("restart requested to run the previous commit")
            return receipt
        receipt["restart"] = "manual"
        _note_restart(receipt, "owner")
        if held is not None:
            log(f"not restarted: {held}")
    log("restart Nerva to run the previous commit")
    receipt["action_needed"] = _join_needed(receipt.get("action_needed"), _RESTART_WORDS)
    _save_current(receipt)
    hub_update.left_to_owner(receipt.get("action_id"))
    return receipt


def _auto_rollback(receipt: dict, reason: str, *, restart: bool, was_cut_off: bool = False) -> dict:
    """Move a failed update back. The callers inside Nerva read the stops first (H084); the
    owner's offline command does not, and never restarts."""
    with checkout_lock("rollback", receipt["id"]):
        return _move_back(receipt, reason, restart=restart, was_cut_off=was_cut_off)


def _move_back(receipt: dict, reason: str, *, restart: bool, was_cut_off: bool) -> dict:
    receipt.pop("rollback_held", None)
    log = _logger_for(receipt)
    _phase(receipt, "rolling_back")
    receipt["rollback_reason"] = reason
    _save_current(receipt)
    back = _return_to(receipt["from"], log, leaving=receipt["to"], cut_off=was_cut_off,
                      reinstall=bool(receipt.get("dependencies_changed")) and receipt.get("pip_ran") is not False)
    _record_return(receipt, back)
    if not back["git"]:
        if was_cut_off:                # the record stays: the next try needs it
            return _blocked(receipt, log, _FILES_BLOCKED)
        return _close_current(receipt, "rollback_failed", reason="git_reset_failed")
    planned = "self" if restart and _can_restart_itself() else "manual"
    if _data_wanted(receipt):
        # fail safe: when a migration may have run, the pre-update data comes back (the update
        # trust and receipts under update/ are kept as they are: backup.restore_backup)
        _record_data_restore_stage(receipt, log, planned)
    (_give_back_stash if was_cut_off else _restore_stash)(receipt, log)
    _phase(receipt, "rolled_back_restarting")
    _save_current(receipt)
    _append_receipt({**receipt, "result": None})
    return _finish_moved_back(receipt, log, planned, _automatic_halt)


def _join_needed(before: str | None, more: str) -> str:
    return f"{before}; {more}" if before else more


def _rollback_result(receipt: dict, booted_from: str | None) -> tuple[str, str | None]:
    """How a rollback ends once the previous code has booted: never ``rolled_back`` while the
    previous dependencies or the pre-update data the rollback needed are not in place."""
    target = receipt["to"] if receipt.get("kind") == "rollback" else receipt["from"]
    if booted_from != target:
        return "rollback_incomplete", "booted_from_another_commit"
    if receipt.get("dependencies_restored") is False:
        return "rollback_incomplete", "dependency_reinstall_failed"
    if _data_wanted(receipt):
        # A stage is not a restore. Legacy bool-only receipts and missing/malformed/stale
        # completion records remain incomplete; only the exact applied stage is proof.
        legacy_claim = receipt.get("data_restored") is True
        receipt["data_restored"] = False
        identity = receipt.get("data_restore_stage")
        if receipt.get("data_restore_staged") is not True:
            # Old receipts used data_restored to mean "stage_restore returned ok". A true
            # legacy value might still be waiting for boot application, so do not claim it
            # was never staged or treat it as completion.
            reason = ("data_restore_identity_missing" if legacy_claim
                      else "data_restore_not_staged")
            return _data_restore_incomplete(receipt, reason)
        if (not isinstance(identity, dict)
                or not isinstance(identity.get("name"), str) or not identity["name"]
                or not isinstance(identity.get("staged_at"), str) or not identity["staged_at"]
                or not isinstance(identity.get("sha256"), str)
                or re.fullmatch(r"[0-9a-f]{64}", identity["sha256"]) is None):
            return _data_restore_incomplete(receipt, "data_restore_identity_missing")
        try:
            from agents.core import backup
            restored = backup.last_restore()
        except Exception:  # noqa: BLE001 — unreadable proof must fail closed as incomplete
            restored = None
        if not isinstance(restored, dict):
            return _data_restore_incomplete(receipt, "data_restore_unconfirmed")
        if any(restored.get(key) != identity[key] for key in ("name", "staged_at", "sha256")):
            return _data_restore_incomplete(receipt, "data_restore_unconfirmed")
        if restored.get("status") != "restored" or restored.get("ok") is not True:
            return _data_restore_incomplete(receipt, "data_restore_failed")
        receipt["data_restored"] = True
    if receipt.get("stash") is not None and receipt.get("stash_restored") is not True:
        return "rollback_incomplete", "owner_stash_not_restored"
    return "rolled_back", None


def _data_restore_incomplete(receipt: dict, reason: str) -> tuple[str, str]:
    receipt["data_restored"] = False
    name = str(receipt.get("backup") or "the pre-update backup")
    hint = (f"verify data restore {name}: inspect backups/last-restore.json; if the exact "
            f"stage was not restored successfully, restore it with `nerva backup restore {name}`")
    receipt["action_needed"] = _join_needed(receipt.get("action_needed"), hint)
    return "rollback_incomplete", reason


def on_boot() -> dict | None:
    """Called once by the hub's start: finish a rollback, or start the post-restart check."""
    try:
        _BOOT.update(commit=head(), started_at=time.time())
        try:
            hub_update.resume_after_restart()
        except Exception:  # noqa: BLE001 — a log that cannot go on never costs the update its check
            logger.warning("the last restart's log could not be taken up", exc_info=True)
        receipt = current()
        if not receipt:
            return None
        # H160: the page that followed the update goes on following it here
        followed = hub_update.adopt(receipt.get("action_id"), str(receipt.get("kind")),
                                    lines=receipt.get("log"), started_at=receipt.get("started_at"))
        if followed is not None:
            hub_update.note_phase(followed["id"], str(receipt.get("phase")))
            hub_update._log(followed, f"Nerva started again from commit {str(_BOOT['commit'])[:12]}")
        if receipt.get("phase") in ("rolled_back_restarting", "restarting", "verifying"):
            _note_started(receipt)
            _save_current(receipt)
        if receipt.get("phase") == "rolled_back_restarting":
            result, problem = _rollback_result(receipt, _BOOT["commit"])
            _drop_needed(receipt, _RESTART_WORDS)      # that is this start
            extra: dict[str, Any] = {"booted_from": _BOOT["commit"]}
            if problem:
                extra["rollback_problem"] = problem
                logger.error("update %s: rollback incomplete (%s): %s", receipt["id"], problem,
                             receipt.get("action_needed") or "see the receipt")
            else:
                logger.warning("update %s: rolled back", receipt["id"])
            return _audit_end(_close_current(receipt, result, **extra))
        if receipt.get("kind") == "update" and receipt.get("phase") in ("restarting", "verifying"):
            threading.Thread(target=verify_after_restart, name="hub-update-verify", daemon=True).start()
            return receipt
        if cut_off(receipt) and receipt.get("recovered") in ("unchanged", "left_alone"):
            return _audit_end(_close_current(receipt, "failed", reason="interrupted"))   # boot_guard put it right
        if followed is not None:   # the last hub ended in the middle of it, and nothing goes on with it
            hub_update._log(followed, f"the {followed['kind']} was cut off at: {str(receipt.get('phase')).replace('_', ' ')}. "
                                      "Nothing is running now. With Nerva stopped, `nerva update repair` puts it right")
            hub_update._finish(followed, "failed", {"result": "interrupted"})
    except Exception:  # noqa: BLE001 — the post-update check must never keep the hub from starting
        logger.exception("post-update boot step failed")
    return None


def _recover_at_boot(receipt: dict) -> bool:
    """:func:`boot_guard` for an update that was cut off. True when the files moved back."""
    if worker := _worker(receipt):
        who = f"process {worker}" if worker > 0 else "the hub that is running"
        raise SystemExit(f"Nerva did not start: {who} is applying an update to this install. "
                         "Start Nerva again when it has finished")
    if held := hub_update.halt_on_disk():
        receipt["boots"] = int(receipt.get("boots") or 0) + 1     # this start may be the new code's
        receipt.setdefault("interrupted_at", update_repair.step_of(receipt))
        _save_current(receipt)
        _hold_rollback(receipt, held, f"cut off while {receipt['interrupted_at']}")
        return False
    receipt["recoveries"] = int(receipt.get("recoveries") or 0) + 1
    _save_current(receipt)
    if receipt["recoveries"] > max_boots():
        receipt["action_needed"] = "run `nerva update repair` with Nerva stopped"
        _save_current(receipt)
        return False
    return recover_cut_off(receipt).get("phase") == "rolled_back_restarting"


def boot_guard(missing: tuple[str, ...] = ()) -> bool:
    """``serve.py``, before the hub is imported: count boots of an unverified update; past
    :func:`max_boots` the new code is not starting, so roll back without it. True when the
    checkout was moved back (the caller re-executes so only the previous code runs).

    H084: while a stop is engaged nothing is moved and this start goes on; the first start
    after it is lifted rolls back. Until the checkout has moved back nothing more of this
    release may be imported here: its import error would end the guard without a rollback.

    ``missing`` names packages this start needs and does not find: an update that has not been
    verified cannot start without them, so it is not tried again. An update (or rollback) that
    was cut off in the middle is put right first (:func:`recover_cut_off`)."""
    try:
        receipt = current()
        busy = _busy()
        if busy and not (cut_off(receipt) and _worker(receipt)):
            # H013: another profile's hub, or a person, moves the files this start would load
            raise SystemExit(f"Nerva did not start: {busy}. Start Nerva again when it has finished")
        if cut_off(receipt):
            return _recover_at_boot(receipt)
        if not receipt or receipt.get("kind") != "update" or receipt.get("phase") not in ("restarting", "verifying"):
            return False
        receipt["boots"] = int(receipt.get("boots") or 0) + 1
        _save_current(receipt)
        lacking = bool(missing) and bool(receipt.get("dependencies_changed"))   # else the update did not take them
        if receipt["boots"] <= max_boots() and not lacking:
            return False
        reason = (f"the updated hub lacks packages it needs: {', '.join(missing)}" if lacking else
                  f"the updated hub did not finish starting in {max_boots()} attempts")
        held = hub_update.halt_on_disk()
        if held is not None:
            _hold_rollback(receipt, held, reason)
            return False
        receipt.setdefault("log", []).append(reason)
        done = _auto_rollback(receipt, reason, restart=False)
        return done.get("phase") == "rolled_back_restarting"
    except Exception:  # noqa: BLE001
        logger.exception("update boot guard failed")
        return False


# ── rollback as a command ──────────────────────────────────────────────────────

_ROLLBACK_KEYS = ("operation", "receipt", "from", "to", "backup", "restore_data", "dependencies_changed")


def last_update() -> dict | None:
    """The newest finished update receipt (verified), or None."""
    for row in reversed(receipts(500)):
        if row.get("kind") == "update" and row.get("result") == "verified":
            return row
        if row.get("kind") == "rollback" and row.get("result") in ("rolled_back", None):
            return None
    return None


def rollback_plan(restore_data: bool | None = None) -> dict:
    last = last_update()
    refused = []
    if last is None:
        refused.append("nothing_to_roll_back")
    if current() or _kept_from():
        refused.append("update_in_progress")
    if not _restart_ready():
        refused.append("restart_manual")
    now = head()
    if last and now != last.get("to"):
        refused.append("head_moved")
    if _dirty():
        refused.append("dirty_tree")
    restore = bool(last.get("migrations")) if (last and restore_data is None) else bool(restore_data)
    return {"can_rollback": not refused, "refused": refused, "receipt": (last or {}).get("id"),
            "from": now, "to": (last or {}).get("from"), "backup": (last or {}).get("backup"),
            "restore_data": restore, "dependencies_changed": bool((last or {}).get("dependencies_changed")),
            "from_version": (last or {}).get("to_version"), "to_version": (last or {}).get("from_version")}


def request_rollback(orch: Any, restore_data: bool | None = None, *, requested_by: str = "owner") -> dict:
    from agents.core.autonomy import irreversible

    _refuse_under_stop(orch)
    rp = rollback_plan(restore_data)
    if not rp["can_rollback"]:
        raise UpdateRefused(rp["refused"][0], "; ".join([*rp["refused"], *filter(None, [_kept_from()])]))
    payload = {"operation": ROLLBACK_KIND, **{k: rp[k] for k in _ROLLBACK_KEYS if k != "operation"}}
    preview = {"action": f"Roll Nerva back {rp['from_version'] or '?'} → {rp['to_version'] or '?'}",
               "from": rp["from"], "to": rp["to"],
               "data": f"restore the pre-update backup {rp['backup']} (data written since the update is lost); "
                       "the update trust and the update receipts under update/ are kept as they are now"
               if rp["restore_data"] else "kept as it is",
               "dependencies": "the previous lock is reinstalled and the packages the update's lock added are "
                               "removed (reported incomplete, with the command to run, if the reinstall fails)"
               if rp["dependencies_changed"] else "unchanged",
               "effect": "moves the checkout back to the commit before the update and restarts Nerva"}
    queued = irreversible.enqueue(orch, ROLLBACK_KIND, title=f"Roll Nerva back to {str(rp['to'])[:12]}",
                                  payload=payload, preview=preview)
    if "pending" not in queued:
        raise UpdateRefused(str(queued.get("refused") or "approval_queue_unavailable"), queued.get("detail") or "")
    _remember_card(ROLLBACK_KIND, queued["pending"], payload)
    _audit(orch, requested_by, "hub.update.rollback_requested", f"rollback to {rp['to']} requested",
           {"receipt": rp["receipt"], "task_id": queued["pending"]})
    return {"pending": queued["pending"], "plan": rp}


def _rollback_command(payload: dict, approved_by: str, task_id: Any, action_record: dict | None, **kw: Any) -> dict:
    """:func:`_rollback_steps` with the checkout held (H013), as :func:`_run_pipeline`."""
    with ExitStack() as held:
        return _rollback_steps(payload, approved_by, task_id, action_record, **kw,
                               refused=_take_checkout(held, "rollback", new=True))


def _rollback_steps(payload: dict, approved_by: str, task_id: Any, action_record: dict | None,
                    *, restart: bool = True, kill_switch: Any = None, refused: UpdateRefused | None = None) -> dict:
    """Roll back to the commit the card (or the owner's offline command) names. Inside the hub
    (``restart``) the stops are read before the first change and again before the restart, not
    in between (H084, :func:`_finish_moved_back`); offline, a person at the machine is the authority and nothing restarts."""
    receipt: dict[str, Any] = {"id": uuid.uuid4().hex[:12], "kind": "rollback", "of": payload.get("receipt"),
                               "from": payload["from"], "to": payload["to"], "backup": payload.get("backup"),
                               "restore_data": bool(payload.get("restore_data")), "approved_by": approved_by,
                               "dependencies_changed": bool(payload.get("dependencies_changed")),
                               "runner": _process(os.getpid()), "branch": _branch(),
                               "task_id": task_id, "started_at": time.time(),
                               "action_id": (action_record or {}).get("id")}
    log = _Logger(action_record, receipt, _SAY["to"])
    _phase(receipt, "started")
    if refused is not None:
        return _refused_by_lock(receipt, log, refused)
    if current():
        return _close_current(receipt, "refused", reason="update_in_progress")
    _name_in_lock("rollback", receipt)
    if restart and (held := hub_update.restart_halt(kill_switch)):
        return _close_current(receipt, "refused", reason=held)
    if head() != payload["from"]:
        return _close_current(receipt, "refused", reason="head_moved")
    if _dirty():
        return _close_current(receipt, "refused", reason="dirty_tree")
    _save_current(receipt)
    return _finish_rollback(receipt, log, restart=restart, kill_switch=kill_switch)


def _finish_rollback(receipt: dict, log, *, restart: bool, kill_switch: Any, was_cut_off: bool = False) -> dict:
    back = _return_to(receipt["to"], log, reinstall=bool(receipt.get("dependencies_changed")),
                      leaving=receipt["from"], cut_off=was_cut_off)
    _record_return(receipt, back)
    if not back["git"]:
        if was_cut_off:
            return _blocked(receipt, log, _FILES_BLOCKED)
        return _close_current(receipt, "failed", reason="git_reset_failed")
    planned = "self" if restart and _can_restart_itself() else "manual"
    if receipt["restore_data"]:
        _record_data_restore_stage(receipt, log, planned)
    _phase(receipt, "rolled_back_restarting")
    _save_current(receipt)
    _append_receipt({**receipt, "result": None})
    return _finish_moved_back(receipt, log, planned, lambda: hub_update.restart_halt(kill_switch))


def rollback_offline(restore_data: bool | None = None) -> dict:
    """Roll back with no hub running (``nerva update rollback --offline``): an update stuck
    unverified is rolled back like a failed check; otherwise the last verified update.

    A person at the machine runs this, so a stop does not hold it (H084): it is the way out
    of an update that never starts while its automatic rollback is held. It restarts nothing
    and leaves the stop engaged."""
    from agents.core import install_identity

    load_keys()
    if install_identity.hub_lock_held_elsewhere():
        raise UpdateRefused("hub_running", "a hub is running: ask it (`nerva update rollback`)")
    if current() is None and last_update() is None:
        raise UpdateRefused("nothing_to_roll_back")
    with alone("rollback"):              # H013: and none starts while the files move
        return _rollback_here(restore_data)


def _rollback_here(restore_data: bool | None) -> dict:
    stuck = current()
    if cut_off(stuck):
        if worker := _worker(stuck):
            raise UpdateRefused("update_in_progress", f"process {worker} is working on it")
        if restore_data is not None and stuck["kind"] == "update":
            stuck.update(migrations=bool(restore_data), never_served=not restore_data)
        return settle_offline(recover_cut_off(stuck))
    if stuck and stuck.get("kind") == "update" and stuck.get("phase") in ("restarting", "verifying"):
        if restore_data is not None:
            stuck["migrations"] = bool(restore_data)
        return _auto_rollback(stuck, "rolled back by the owner from the command line", restart=False)
    if stuck:
        raise UpdateRefused("update_in_progress", f"phase {stuck.get('phase')}")
    last = last_update()
    if last is None:
        raise UpdateRefused("nothing_to_roll_back")
    _refuse_on_top()
    now = head()
    if now != last.get("to"):
        raise UpdateRefused("head_moved")
    if _dirty():
        raise UpdateRefused("dirty_tree")
    restore = bool(last.get("migrations")) if restore_data is None else bool(restore_data)
    payload = {"operation": ROLLBACK_KIND, "receipt": last["id"], "from": now, "to": last["from"],
               "backup": last.get("backup"), "restore_data": restore,
               "dependencies_changed": bool(last.get("dependencies_changed"))}
    return _rollback_command(payload, "owner (command line)", None, None, restart=False)


# ── status ─────────────────────────────────────────────────────────────────────

def status() -> dict:
    """Trust, the update in flight and the last receipts (the HUD and ``nerva update status``)."""
    in_flight = current()
    last = receipts(20)
    return {"trust": trust_status(), "auto_rollback_limits": AUTO_ROLLBACK_LIMITS,
            "in_progress": _in_progress(in_flight) if in_flight else None, "lock": lock_status(),
            "last_receipt": _public(last[-1]) if last else None,
            "receipts": [_public(r) for r in last], "rollback": {
                k: v for k, v in rollback_plan().items() if k in ("can_rollback", "refused", "to", "restore_data")}}


def _in_progress(row: dict) -> dict:
    """The record in flight, and for one that was cut off with nothing working on it what to do."""
    out = _public(row)
    if cut_off(row) and _worker(row) is None and not hub_update.live(row.get("action_id")):
        out.setdefault("interrupted_at", update_repair.step_of(row))
        out["action_needed"] = out.get("action_needed") or (
            f"it was cut off while {out['interrupted_at']}: stop Nerva and start it again, or run "
            "`nerva update repair` with Nerva stopped")
    return out


def _public(row: dict) -> dict:
    keep = ("id", "kind", "from", "to", "of", "target_ref", "from_version", "to_version", "signer", "backup",
            "migrations", "dependencies_changed", "restore_data", "data_restore_staged", "data_restored",
            "approved_by", "task_id",
            "started_at", "ended_at", "phase", "result", "reason", "rollback_reason", "action_id", "boots",
            "stash", "stash_restored", "action_needed", "dependencies_restored", "packages_left_installed", "rollback_problem",
            "booted_from", "rollback_held", "interrupted_at", "recovered", "detail", "restart_evidence", "log")
    out = {k: row.get(k) for k in keep if k in row}
    held = row.get("rollback_held")
    if held in STOP_WORDS and cut_off(row):
        out["action_needed"] = _join_needed(
            row.get("action_needed"),
            f"an update was cut off while {row.get('interrupted_at')} and going back is held: {STOP_WORDS[held]}, "
            "and the next start of Nerva puts it right; with no hub running, `nerva update repair` works under the stop")
    elif held in STOP_WORDS:
        out["action_needed"] = _join_needed(
            row.get("action_needed"),
            f"the automatic rollback is held: {STOP_WORDS[held]}, and Nerva rolls back if the "
            f"check still fails; {_OFFLINE_WAY}")
    return out


def _audit(orch: Any, actor: str, action: str, why: str, metadata: dict) -> None:
    logger.warning("%s by %s: %s", action, actor, why)
    audit = getattr(orch, "intent_log", None) if orch is not None else None
    if callable(getattr(audit, "record", None)):
        try:
            audit.record(actor=actor, action=action, why=why, cause="hub.update", metadata=metadata)
        except Exception:  # noqa: BLE001 — a projection
            logger.warning("update audit failed", exc_info=True)


def _audit_end(receipt: dict, how: str = "") -> dict:
    """How an update or a rollback went once the hub had started again: nobody asked for this step,
    so the audit log names Nerva, and the person who approved it beside it."""
    from agents.core.app_state import get_orch

    how = how or str(receipt.get("result")).replace("_", " ")
    _audit(get_orch(), "nerva", f"hub.{'rollback' if receipt.get('kind') == 'rollback' else 'update'}.outcome",
           f"{receipt.get('kind')} {str(receipt.get('from'))[:12]} → {str(receipt.get('to'))[:12]}: {how}"[:400],
           {"receipt": receipt.get("id"), "from": receipt.get("from"), "to": receipt.get("to"),
            "result": receipt.get("result"), "approved_by": receipt.get("approved_by"), "task_id": receipt.get("task_id")})
    return receipt


# ── offline CLI (a hub that is not running) ───────────────────────────────────

def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nerva-run -m agents.core.hub_update_apply",
                                 description="Update status and an offline rollback when the hub is not running.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="trust, the update in flight and the last receipts")
    rb = sub.add_parser("rollback", help="roll the last update back (the hub must not be running)")
    rb.add_argument("--yes", action="store_true", help="confirm")
    rb.add_argument("--restore-data", choices=("yes", "no"), default=None)
    args = ap.parse_args(argv)
    if args.cmd == "status":
        print(json.dumps(status(), indent=2, default=str))
        return 0
    if not args.yes:
        print("rollback moves the checkout back and may restore data: add --yes to confirm")
        return 2
    try:
        done = rollback_offline(None if args.restore_data is None else args.restore_data == "yes")
    except UpdateRefused as exc:
        print(f"refused: {exc.code}{' — ' + exc.detail if exc.detail else ''}")
        return 1
    print(json.dumps(_public(done), indent=2, default=str))
    return 0 if done.get("phase") in ("rolled_back_restarting", "rolled_back") else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())


__all__ = ["APPROVAL_KIND", "CHANNEL_KIND", "KINDS", "ROLLBACK_KIND", "TRUST_KIND", "UpdateRefused", "apply_approved",
           "boot_guard", "current", "held_here", "http_probe", "last_update", "on_boot", "plan", "receipts",
           "request_apply", "request_channel", "request_rollback", "request_trust", "rollback_offline", "rollback_plan",
           "ssh_fingerprint", "status", "tracked", "trust_status", "verify_after_restart", "verify_target"]
