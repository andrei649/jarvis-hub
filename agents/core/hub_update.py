"""hub_update.py — restart the hub and check for an update from the HUD (G21 · H160/H173/H624).

The owner can now see, in the HUD, what code the hub runs and whether it is behind, ask
the remote for news, and restart the hub. Applying an update is deliberately **not**
offered (see "Apply" below).

* **Check** (:func:`check`, read-only, local): the version, the install kind (a git
  checkout, a container, or neither), the branch, the commit, the tracked upstream, how many
  commits the checkout is behind and ahead **as of the last fetch** — with the fetch's age,
  so a stale count is labelled stale — whether the working tree has uncommitted changes to
  tracked files, and whether this process can restart itself.
* **Fetch** (:func:`start_fetch`): one ``git fetch`` of the tracked upstream's remote, run
  in the background with a timeout; its output lines (with any ``user:password@`` in a URL
  removed) are kept as an action log the HUD polls (:func:`action`). One action at a time.
* **Restart** (:func:`restart`): the hub's own restart (``hub_restart``, installed by
  ``serve.py``: a same-pid re-exec on POSIX, the service manager's relaunch on Windows). A
  hub started another way cannot restart itself; that is said, never faked. A staged
  backup restore is applied by that restart, as it is by any start. No approval card stands
  behind this restart, so it reads the stops itself (:func:`restart_halt`, H084): it is
  refused while the emergency stop or a kill-switch halt of every agent or of the owner's
  actions is engaged, the stops that hold the chat ``/restart`` card.

**Apply** — pulling and running new code is host execution and irreversible in the sense
that the code that runs next is not the code that approved it. H624 adds it in
:mod:`agents.core.hub_update_apply`: a trusted-commit check (allowed SSH or OpenPGP signing
keys, or one pinned commit, set through an irreversible-tier card), a plan, a verified
pre-update backup, an irreversible-tier ``hub.update`` card, a fast-forward to the verified
sha, the hash-pinned lock, a restart, a post-restart check and an automatic rollback.
:func:`check` reports ``can_apply`` and, while it is false, its reasons in ``apply_refused``.

git runs with a fixed argv (never a shell), ``GIT_TERMINAL_PROMPT=0``, no pager, its
fsmonitor and hooks turned off and the ``ext::`` transport refused for the call, a timeout,
and in the hub's own checkout, with a minimal environment (PATH, HOME, locale, proxy and CA
variables, the ssh agent socket) — never the hub's own secrets or inherited ``GIT_*``.
A log line drops a URL's userinfo (to the last ``@``) and its whole query string.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess  # nosec B404 - fixed argv, no shell, the hub checkout only
import threading
import time
import uuid
from collections import deque
from contextlib import suppress
from pathlib import Path
from typing import Any

logger = logging.getLogger("jarvis.hub_update")

GIT_TIMEOUT_S = 10
FETCH_TIMEOUT_S = 120
MAX_LOG_LINES = 200
MAX_LINE_CHARS = 400
MAX_ACTIONS = 8
RESTART_CONFIRM = "restart"
RESTART_DELAY_S = 0.5
_FETCH_STATE_NAME = "nerva-update-fetch.json"

_LOCK = threading.Lock()
_ACTIONS: dict[str, dict] = {}
_ORDER: deque[str] = deque()
#: Review m2: the userinfo runs to the LAST '@' before the host (a password may hold '@'),
#: and a URL's query string (where tokens travel) is dropped whole.
_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s?#]*@")
_QUERY = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^\s?#]*)\?[^\s#]*")
#: The only variables the subprocess gets from the hub's environment (never the hub's secrets).
_GIT_ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "TMPDIR", "TEMP", "TMP", "SSH_AUTH_SOCK", "SYSTEMROOT",
                 "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "COMSPEC",
                 "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
                 "SSL_CERT_FILE", "SSL_CERT_DIR", "GIT_SSL_CAINFO")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_REMOTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _git_dir() -> Path | None:
    dot_git = repo_root() / ".git"
    try:
        if dot_git.is_dir():
            return dot_git
        if dot_git.is_file():
            lines = dot_git.read_text(encoding="utf-8", errors="replace").splitlines()
            if lines and lines[0].startswith("gitdir:"):
                raw = lines[0][len("gitdir:"):].strip()
                resolved = Path(raw) if os.path.isabs(raw) else (repo_root() / raw)
                return resolved if resolved.is_dir() else None
    except OSError:
        return None
    return None


def _fetch_state_file() -> Path | None:
    git_dir = _git_dir()
    return None if git_dir is None else git_dir / _FETCH_STATE_NAME


def _write_fetch_state(payload: dict[str, Any]) -> None:
    path = _fetch_state_file()
    if path is None:
        return
    tmp = path.with_name(f".{_FETCH_STATE_NAME}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        with suppress(OSError):
            tmp.unlink()


def _read_fetch_state() -> dict[str, Any] | None:
    path = _fetch_state_file()
    if path is None:
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    data = dict(raw)
    if data.get("status") == "running":
        action_id = data.get("id")
        with _LOCK:
            in_mem = isinstance(action_id, str) and _ACTIONS.get(action_id, {}).get("status") == "running"
        if not in_mem:
            from agents.core.install_identity import _pid_alive

            pid = data.get("pid")
            other_live = (
                isinstance(pid, int)
                and not isinstance(pid, bool)
                and pid > 0
                and pid != os.getpid()
                and _pid_alive(pid)
            )
            if not other_live:
                data["status"] = "interrupted"
                data.setdefault("reason", "process_exited_during_fetch")
    return data


def _git_argv(*args: str) -> list[str]:
    return ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
            "-c", "core.pager=cat", "-c", "protocol.ext.allow=never", "--no-pager", *args]


def _git_env() -> dict[str, str]:
    from agents.core.env_config import env_str

    env = {k: v for k in _GIT_ENV_KEEP if (v := env_str(k))}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": "", "LC_ALL": "C"})
    return env


def _git(*args: str, timeout: float = GIT_TIMEOUT_S) -> tuple[int, str, str]:
    try:
        done = subprocess.run(_git_argv(*args), cwd=repo_root(), capture_output=True, text=True,  # nosec B603 B607
                              timeout=timeout, env=_git_env(), check=False)
    except FileNotFoundError:
        return 127, "", "git is not installed"
    except subprocess.TimeoutExpired:
        return 124, "", "git timed out"
    except OSError as exc:
        return 126, "", type(exc).__name__
    return done.returncode, done.stdout.strip(), done.stderr.strip()


def clean_line(line: str) -> str:
    """A log line without credentials in URLs or control characters, bounded."""
    line = _QUERY.sub(r"\1?[redacted]", _USERINFO.sub(r"\1", line))
    line = _CONTROL.sub("", line)
    return line[:MAX_LINE_CHARS]


def _install_kind() -> str:
    try:
        from agents.core.host_identity import identity

        if identity().container:
            return "container"
    except Exception:  # noqa: BLE001 — an unknown host is not a container claim
        logger.debug("host identity unavailable", exc_info=True)
    return "git" if (repo_root() / ".git").exists() else "not_git"


def _fetched_age() -> float | None:
    code, out, _ = _git("rev-parse", "--git-path", "FETCH_HEAD")
    if code != 0 or not out:
        return None
    path = Path(out) if os.path.isabs(out) else repo_root() / out
    try:
        stat = path.stat()
        return max(0.0, time.time() - stat.st_mtime) if stat.st_size else None
    except OSError:
        return None


def restart_mode() -> str:
    from agents.core import hub_restart

    return "self" if hub_restart.available() else "manual"


def check() -> dict:
    """What the hub runs and how it stands against its upstream — local reads only."""
    from agents import __version__

    install = _install_kind()
    body: dict[str, Any] = {"version": __version__, "install": install, "restart": restart_mode(),
                            "branch": None, "commit": None, "upstream": None, "channel": None,
                            "behind": None, "ahead": None, "fetched_seconds_ago": None,
                            "last_fetch": None, "dirty": None, "can_apply": False,
                            "manual_steps": "docs/UPGRADE.md"}
    from agents.core import hub_update_apply

    trust = hub_update_apply.trust_status()
    body["trust"] = trust
    reasons = []
    if not trust["configured"]:
        reasons.append("no trusted signature key or pinned commit is configured, so no commit can be "
                       "verified: pin one first (`nerva update trust`), or update by hand (docs/UPGRADE.md)")
    in_flight = hub_update_apply.current()
    body["in_progress"] = hub_update_apply._public(in_flight) if in_flight else None
    last = hub_update_apply.receipts(1)
    body["last_receipt"] = hub_update_apply._public(last[-1]) if last else None
    if in_flight:
        reasons.append("an update or rollback is in progress")
    if install == "container":
        reasons.append("a container is updated by pulling a new image, not from inside it")
    if install != "git":
        body["apply_refused"] = reasons
        return body
    code, branch, _ = _git("rev-parse", "--abbrev-ref", "HEAD")
    body["branch"] = branch if code == 0 and branch != "HEAD" else None
    code, commit, _ = _git("rev-parse", "--short=12", "HEAD")
    body["commit"] = commit if code == 0 else None
    code, status, _ = _git("status", "--porcelain", "--untracked-files=no")
    body["dirty"] = bool(status) if code == 0 else None
    code, upstream, _ = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if code == 0 and upstream:
        body["upstream"] = upstream
        code, counts, _ = _git("rev-list", "--left-right", "--count", "HEAD...@{u}")
        parts = counts.split() if code == 0 else []
        if len(parts) == 2 and all(p.isdigit() for p in parts):
            body["ahead"], body["behind"] = int(parts[0]), int(parts[1])
        age = _fetched_age()
        body["fetched_seconds_ago"] = None if age is None else round(age)
    else:
        reasons.append("the branch tracks no upstream")
    body["channel"] = {
        "name": body["branch"],
        "upstream": body["upstream"],
        "scope": "installation",
    }
    body["last_fetch"] = _read_fetch_state()
    if body["dirty"]:
        reasons.append("the working tree has uncommitted changes")
    target = hub_update_apply.default_target_status()
    body["target"] = target
    if trust.get("mode") == "pinned":
        # the target is the owner's pinned commit, not the upstream
        if target["commit"] is None:
            reasons.append("the pinned commit is not in this checkout yet: fetch it first")
        elif target["commit"] == hub_update_apply.head():
            reasons.append("nothing to apply: the checkout already runs the pinned commit")
        if "the branch tracks no upstream" in reasons:
            reasons.remove("the branch tracks no upstream")      # a pinned commit needs none
    elif body["behind"] == 0:
        reasons.append("nothing to apply: the checkout is not behind its upstream as of the last fetch")
    if trust["configured"] and target["commit"] and target["signature"] != "verified":
        reasons.append(f"the target {target['commit'][:12]} is not verified against the pinned trust "
                       f"({target.get('reason') or 'unverified'})")
    if body["restart"] != "self":
        reasons.append("this hub cannot restart itself, so the new code could not be checked after the update")
    body["apply_refused"] = reasons
    body["can_apply"] = not reasons
    return body


# ── actions (a fetch), polled by the HUD ───────────────────────────────────────

def _new_action(kind: str) -> dict | None:
    with _LOCK:
        if any(a["status"] == "running" for a in _ACTIONS.values()):
            return None
        action_id = uuid.uuid4().hex[:16]
        record = {"id": action_id, "kind": kind, "status": "running", "started_at": time.time(),
                  "ended_at": None, "lines": [], "result": None}
        _ACTIONS[action_id] = record
        _ORDER.append(action_id)
        while len(_ORDER) > MAX_ACTIONS:
            _ACTIONS.pop(_ORDER.popleft(), None)
        return record


def _log(record: dict, line: str) -> None:
    with _LOCK:
        if len(record["lines"]) < MAX_LOG_LINES:
            record["lines"].append(clean_line(line))


def _finish(record: dict, status: str, result: dict | None = None) -> None:
    with _LOCK:
        record["status"] = status
        record["ended_at"] = time.time()
        record["result"] = result


def action(action_id: str) -> dict | None:
    with _LOCK:
        record = _ACTIONS.get(action_id)
        return None if record is None else {**record, "lines": list(record["lines"])}


def _remote_of(upstream: str | None) -> str | None:
    if not upstream or "/" not in upstream:
        return None
    remote = upstream.split("/", 1)[0]
    return remote if _REMOTE.match(remote) else None


def _run_fetch(record: dict, remote: str) -> None:
    _log(record, f"$ git fetch --prune {remote}")
    code, out, err = _git("fetch", "--prune", "--no-recurse-submodules", remote, timeout=FETCH_TIMEOUT_S)
    for line in (out + "\n" + err).splitlines():
        if line.strip():
            _log(record, line)
    if code != 0:
        _log(record, f"git fetch ended with code {code}")
        _finish(record, "failed", {"code": code})
        persisted_status = "interrupted" if (code in (124, 130, 143) or code < 0) else "failed"
        _write_fetch_state({
            "id": record.get("id"),
            "status": persisted_status,
            "remote": remote,
            "pid": os.getpid(),
            "started_at": record.get("started_at"),
            "ended_at": record.get("ended_at"),
            "code": code,
        })
        return
    after = check()
    _log(record, f"behind {after.get('behind')} · ahead {after.get('ahead')} · upstream {after.get('upstream')}")
    _finish(record, "ok", {k: after.get(k) for k in ("behind", "ahead", "upstream", "commit")})
    _write_fetch_state({
        "id": record.get("id"),
        "status": "ok",
        "remote": remote,
        "pid": os.getpid(),
        "started_at": record.get("started_at"),
        "ended_at": record.get("ended_at"),
        "code": 0,
        "behind": after.get("behind"),
        "ahead": after.get("ahead"),
        "upstream": after.get("upstream"),
        "commit": after.get("commit"),
    })


def start_fetch() -> tuple[dict | None, str | None]:
    """Start a background fetch: ``(action, None)`` or ``(None, refusal reason)``."""
    if _install_kind() != "git":
        return None, "not_a_git_checkout"
    code, upstream, _ = _git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    remote = _remote_of(upstream) if code == 0 else None
    if remote is None:
        return None, "no_upstream"
    record = _new_action("fetch")
    if record is None:
        return None, "action_running"
    _write_fetch_state({
        "id": record["id"],
        "status": "running",
        "remote": remote,
        "pid": os.getpid(),
        "started_at": record.get("started_at"),
        "ended_at": None,
        "code": None,
    })
    threading.Thread(target=_run_fetch, args=(record, remote), name="hub-update-fetch", daemon=True).start()
    return action(record["id"]), None


#: H084 — the kill-switch scope the owner's own restart reads. ``KillSwitch.is_halted``
#: answers True for it under a halt of every agent (``global``) or of the owner's actions
#: (``owner``): the halts that hold the chat ``/restart`` card, whose agent is ``owner``.
#: A halt of one other agent does not hold it.
RESTART_HALT_SCOPE = "owner"


def restart_halt(kill_switch: Any = None) -> str | None:
    """Why the hub's own restart is held right now, or None when no stop is engaged (H084).

    The chat ``/restart`` is an approval card: the autonomy loop does not tick under the
    emergency stop, and the worker holds the card under a halt of every agent or of the
    owner. The owner's restart from the HUD has no card, so this reads the same two stops:
    ``"estop_engaged"`` while the install's emergency stop is on, ``"kill_switch_engaged"``
    while *kill_switch* (the orchestrator's live one) holds such a halt. Without a live kill
    switch (the hub is still starting, or its component did not load) the kill switch's own
    file is read (:func:`_persisted_kill_switch`): only a missing file reads as released, and
    a file that cannot be read or does not hold a JSON object counts as a halt. Only an
    explicit ``False`` reads as released: a stop that cannot be read counts as engaged.
    Blocking but cheap: the emergency stop's own check, and a small file read when there is
    no live kill switch.
    """
    try:
        from agents.core import estop

        if estop.is_engaged() is not False:
            return "estop_engaged"
        _UNREADABLE.pop("emergency stop", None)
    except Exception as exc:  # noqa: BLE001 — a stop that cannot be read counts as engaged
        _log_unreadable("emergency stop", exc)
        return "estop_engaged"
    source = "kill switch" if kill_switch is not None else "kill switch file"
    try:
        switch = kill_switch if kill_switch is not None else _persisted_kill_switch()
        if switch.is_halted(RESTART_HALT_SCOPE) is not False:
            return "kill_switch_engaged"
        _UNREADABLE.pop(source, None)
    except Exception as exc:  # noqa: BLE001 — as above
        _log_unreadable(source, exc)
        return "kill_switch_engaged"
    return None


#: the stops that could not be read, with the kind of fault last logged for each
_UNREADABLE: dict[str, type] = {}


def _log_unreadable(source: str, exc: Exception) -> None:
    """Log a stop that cannot be read once per fault, until it is read as released again: a
    held rollback reads the stops every few seconds for as long as it is held."""
    if _UNREADABLE.get(source) is type(exc):
        return
    _UNREADABLE[source] = type(exc)
    logger.warning("%s unreadable; maintenance of this hub is held", source, exc_info=exc)


def _saved_halts(path: Path) -> dict:
    """The halts the kill switch's file holds, by scope (H084).

    The kill switch's own loader reads a file it cannot read or parse as no halt at all,
    which would let a damaged file release the restart. Only a missing file is no halt here;
    a file that cannot be read (a folder in its place, no permission, bytes that are not
    UTF-8) or that does not hold a JSON object raises, and the caller counts that as engaged."""
    try:
        halts = json.loads(path.read_bytes().decode("utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(halts, dict):
        raise ValueError("the kill switch's file does not hold a JSON object")
    return halts


def _persisted_kill_switch() -> Any:
    """The kill switch as its own file holds it, for a hub without a live one (H084). The
    halts are read by the kill switch's own rule (``KillSwitch.is_halted``), in memory:
    nothing is written back."""
    from agents.core.security import capability

    halts = _saved_halts(Path(capability.DEFAULT_KILL_PATH))
    switch = capability.KillSwitch(None)   # in memory only: the file is never written from here
    switch._deserialize(halts)
    return switch


def halt_on_disk() -> str | None:
    """:func:`restart_halt` for the boot guard, before the hub is imported (H084): both stops
    from their files, with the standard library and ``agents.core.paths`` only. The release
    that is starting may be one whose modules do not import, and that is a reason to roll it
    back, never a stop: loading ``estop`` or the security package here would turn their import
    error into a halt nobody engaged. A stop that cannot be read still counts as engaged.
    ``serve.py`` repeats this rule (``_fallback_stop``) for a release whose guard, or this
    module, does not import."""
    from agents.core import paths

    try:
        root = paths.install_root()
        profiles = paths.profiles_root(root)
        homes = [root, *(profiles.iterdir() if profiles.is_dir() else ())]
        if any((home / "ESTOP").exists() for home in homes):
            return "estop_engaged"
    except Exception as exc:  # noqa: BLE001 — a stop that cannot be read counts as engaged
        _log_unreadable("emergency stop", exc)
        return "estop_engaged"
    try:
        halts = _saved_halts(paths.data_path("kill_switch.json"))
    except Exception as exc:  # noqa: BLE001 — as above
        _log_unreadable("kill switch file", exc)
        return "kill_switch_engaged"
    return "kill_switch_engaged" if "global" in halts or RESTART_HALT_SCOPE in halts else None


def restart(reason: str = "owner restart from the HUD", *,
            kill_switch: Any = None) -> tuple[dict | None, str | None]:
    """Ask the running hub to restart, shortly after the answer leaves: ``(action, None)``,
    ``(None, "manual")`` when this process cannot restart itself, or ``(None, reason)`` with
    :func:`restart_halt`'s reason while a stop is engaged (H084). The delayed step reads the
    stops again, so a stop engaged after the answer left still holds the restart."""
    from agents.core import hub_restart

    if not hub_restart.available():
        return None, "manual"
    held = restart_halt(kill_switch)
    if held is not None:
        return None, held
    record = _new_action("restart")
    if record is None:
        return None, "action_running"
    _log(record, "restart requested; the hub stops serving, then starts again")

    def _go() -> None:
        held = restart_halt(kill_switch)
        if held is not None:
            logger.warning("hub restart held after it was accepted: %s", held)
            _log(record, f"not restarted: {held}")
            _finish(record, "failed", {"requested": False, "refused": held})
            return
        requested = hub_restart.request(reason)
        _finish(record, "ok" if requested else "failed", {"requested": requested})

    timer = threading.Timer(RESTART_DELAY_S, _go)
    timer.daemon = True
    timer.start()
    return action(record["id"]), None


def reset_for_tests() -> None:
    with _LOCK:
        _ACTIONS.clear()
        _ORDER.clear()
    _UNREADABLE.clear()


__all__ = ["RESTART_CONFIRM", "RESTART_HALT_SCOPE", "action", "check", "clean_line", "halt_on_disk", "repo_root",
           "restart", "restart_halt", "restart_mode", "start_fetch"]
