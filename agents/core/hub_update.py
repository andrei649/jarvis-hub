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
  removed) are kept as an action log the HUD follows (:func:`snapshot`). One action at a time.
* **Restart** (:func:`restart`): the hub's own restart (``hub_restart``, installed by
  ``serve.py``: a same-pid re-exec on POSIX, the service manager's relaunch on Windows). A
  hub started another way cannot restart itself; that is said, never faked. A staged
  backup restore is applied by that restart, as it is by any start. No approval card stands
  behind this restart, so it reads the stops itself (:func:`restart_halt`, H084): it is
  refused while the emergency stop or a kill-switch halt of every agent or of the owner's
  actions is engaged, the stops that hold the chat ``/restart`` card. The HUD's request
  passes a *gate* too: the Action Kernel's verdict (:mod:`agents.core.hub_restart_request`).

**The log goes on through the restart** (H160). An action that stops the hub is not over when
the hub stops: a restart is written to ``update/action.json`` before the stop
(:func:`carry_over`) and the hub that starts next takes it up again under the same id
(:func:`resume_after_restart`), adds what it sees and ends it only once ``/readyz`` answers
ready. An update or a rollback is carried by its receipt instead
(``hub_update_apply.on_boot`` calls :func:`adopt`). :func:`view` is what the HUD reads: an
action whose hub is stopping still reads as running there.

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
from collections.abc import Callable
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any
from urllib.request import getproxies

from agents.core import install_method
from agents.core.env_config import env_str, other_spelling

logger = logging.getLogger("jarvis.hub_update")

GIT_TIMEOUT_S = 10
FETCH_TIMEOUT_S = 120
MAX_LOG_LINES = 200
MAX_LINE_CHARS = 400
MAX_ACTIONS = 8
#: H160 — a finished action is offered to a page that opens later for this long.
RECENT_S = 900
#: H160 — how long the hub that starts after a restart may take until ``/readyz`` is ready,
#: and how long after the stop a start still counts as that restart's own.
READY_WAIT_S = 180.0
CARRY_MAX_S = 600.0
RESTART_CONFIRM = "restart"
RESTART_DELAY_S = 0.5
_FETCH_STATE_NAME = "nerva-update-fetch.json"

_LOCK = threading.Lock()
_ACTIONS: dict[str, dict] = {}
_ORDER: deque[str] = deque()
_VERSION = 0
_STOPPING = False
_ACTION_ID = re.compile(r"[0-9a-f]{16}")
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


#: The git this process runs: the one on the PATH, or another of this computer once that one
#: turned out not to start (H695).
_GIT_PROGRAM = {"path": "git", "looked": ""}


def other_git() -> bool:
    """Look once for a git that runs, after one failed (H695): on Windows the launcher on the
    PATH outlives the program behind it. True when another one is used from here on, and the
    command that failed never ran, so it can be run again."""
    if _GIT_PROGRAM["looked"]:
        return False
    from scripts import update_repair

    found = update_repair.find_git()
    _GIT_PROGRAM["looked"] = found or "none"
    if found is None or found == "git":
        return False
    logger.warning("the git on the PATH does not run; using another one of this computer")
    _GIT_PROGRAM["path"] = found
    return True


def _git_argv(*args: str) -> list[str]:
    return [_GIT_PROGRAM["path"], "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
            "-c", "core.pager=cat", "-c", "protocol.ext.allow=never", "--no-pager", *args]


#: git reaches no other computer with these: it works on the files that are here.
_STAY_HERE = {"GIT_ALLOW_PROTOCOL": "none", "GIT_NO_LAZY_FETCH": "1"}
#: What says how Nerva gets out (docs/PROXY.md); a ``.env`` file can be the only place that does.
_WAY_OUT = ("JARVIS_PROXY", "JARVIS_NO_PROXY", "JARVIS_PROXY_RESOLVES", "JARVIS_CA_BUNDLE", "SSL_CERT_FILE",
            "no_proxy", "NO_PROXY")
#: The proxy of every program, in the order it counts for pip and ``git fetch``. A file of Nerva can name it too.
_EVERY_PROGRAM = ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")
_ENV_LINE = re.compile(r"(?m)^[ \t]*(?:export[ \t]+)?'?([A-Za-z_]+)'?[ \t]*=[ \t]*(.*?)[ \t\r]*$")


class NoWayOut(RuntimeError):
    """Nothing may go to the network as things are. The text says why and what to do."""


def _plain_env() -> dict[str, str]:
    env = {k: v for k in _GIT_ENV_KEEP if (v := env_str(k))}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": "", "LC_ALL": "C"})
    return env


def _git_env() -> dict[str, str]:
    """The environment of git, with the declared way out (H281). That needs modules and packages an
    update that was cut off may have damaged; git then still puts the files right (H695), and may
    not go to the network: around the declared proxy is no way out."""
    env = _plain_env()
    try:
        from agents.core.security import program_door

        return program_door.environment(env, "update") or env
    except Exception as exc:  # noqa: BLE001 — whatever is damaged there, git has to work here
        logger.debug("the declared way out does not load (%s): git stays on this computer", type(exc).__name__)
    return {**{k: v for k, v in env.items() if not k.lower().endswith("_proxy")}, **_STAY_HERE}


def _way_in_the_files() -> dict[str, str]:
    """What the hub's ``.env`` files, or an administrator's pin, say of :data:`_WAY_OUT`, for a
    process that has not loaded them. The package that reads the files may be the missing one:
    plain ``NAME=value`` lines count then. A proxy of :data:`_EVERY_PROGRAM` that only a file names is
    one that only Nerva was told."""
    from agents.core import env_alias, env_provenance

    asked = (*_WAY_OUT, *_EVERY_PROGRAM)
    found = {name: value for name in asked if (value := env_provenance.hub_value(name))}
    for _layer, label, path in [] if env_provenance.dotenv_disabled() else env_provenance.hub_env_files(os.environ):
        if not os.path.lexists(path):
            continue
        if _reads_env_files() and (parsed := env_provenance._file_bindings(path)) is not None:
            _one_answer(env_provenance._layer_fold(parsed[1] or (), {}).refused, label, path)
            continue
        try:
            if not path.is_file():
                raise OSError("not a file")               # a named pipe gives its text only once
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            if "JARVIS_PROXY" in found:
                continue
            raise NoWayOut(f"{label} ({path}) cannot be read here, so it is not known whether it names a proxy. Set "
                           "NERVA_PROXY in the terminal (NERVA_PROXY=direct for none), then run `nerva update repair`") \
                from None
        folded = env_alias.fold({name: value.split(" #", 1)[0].strip(" \t\"'") for name, value in _ENV_LINE.findall(text)})
        _one_answer(folded.refused, label, path)
        found = {**{name: value for name, value in folded.values.items() if value and name in asked}, **found}
    named = next((name for name in _EVERY_PROGRAM if name in found), None)
    if "JARVIS_PROXY" not in found and named is not None and not env_str(named):
        found["JARVIS_PROXY"] = found[named]
    return {name: value for name, value in found.items() if name in _WAY_OUT}


def _one_answer(refused: tuple[str, ...], label: str, path: Path) -> None:
    """Both spellings of a variable with different values name no value (RB-2), and that is not "none declared"."""
    if name := next((name for name in _WAY_OUT if name in refused), None):
        raise NoWayOut(f"{label} ({path}) sets {other_spelling(name)} and {name} to different values: "
                       "keep one of them, then run `nerva update repair`")


def _reads_env_files() -> bool:
    try:
        import dotenv.parser  # noqa: F401
    except ImportError:
        return False
    return True


@contextmanager
def declared_way():
    """The way out the owner declared holds for what runs in here, also in a process that has not
    loaded the hub's ``.env`` files: the repair, and the guard before a start. They are not loaded
    for good, because the start that follows loads them itself."""
    from agents.core import env_provenance

    before: dict[str, str | None] = {}
    try:
        if env_provenance._HUB_LOADED is None or not _reads_env_files():
            try:
                found = _way_in_the_files()
            except NoWayOut:
                raise
            except Exception as exc:  # noqa: BLE001 — a damaged file of Nerva: unknown is not "none declared"
                raise NoWayOut(f"what says how Nerva goes out cannot be read ({type(exc).__name__}): run "
                               "`python scripts/update_repair.py --files`") from None
            before = {name: env_str(name) or None for name in found}
            os.environ.update(found)
        yield
    finally:
        for name, value in before.items():
            os.environ.pop(name, None)
            if value is not None:
                os.environ.update({name: value})


def way_out_env(instead: str) -> dict[str, str]:
    """The environment of what has to reach another computer: pip, and ``git fetch``. While the part
    that gives programs the declared way out is itself damaged, they get the proxy this computer
    declares for every program, or none when it declares none. A proxy that only Nerva was told is
    given to no program (H281): :class:`NoWayOut` then says so, with what to do *instead*."""
    env = _git_env()
    if "GIT_ALLOW_PROTOCOL" not in env:
        return env
    env, own = _plain_env(), env_str("JARVIS_PROXY").strip()
    if own.lower() == "direct":
        env = {**{k: v for k, v in env.items() if not k.lower().endswith("_proxy")}, "NO_PROXY": "*", "no_proxy": "*"}
    elif own:
        raise NoWayOut("NERVA_PROXY names a proxy, or a proxy is named only in Nerva's .env file, and the part of Nerva that "
                       f"lets programs use it does not load. {instead}")
    else:
        # the system's own settings on macOS and Windows too, where an address can lack its scheme
        env.update({f"{kind}_proxy": value if "://" in value or kind == "no" else f"http://{value}"
                    for kind, value in getproxies().items() if value and kind in ("http", "https", "all", "no")})
    try:
        from agents.core import tls_trust

        if bundle := tls_trust.program_bundle():
            env.update(PIP_CERT=str(bundle), GIT_SSL_CAINFO=str(bundle))
    except Exception as exc:  # noqa: BLE001 — they then trust their own list, and say so when that is too little
        logger.warning("the certificates in NERVA_CA_BUNDLE cannot be handed on (%s)", type(exc).__name__)
    return env


def _git(*args: str, timeout: float = GIT_TIMEOUT_S) -> tuple[int, str, str]:
    done = _git_once(*args, timeout=timeout)
    return _git_once(*args, timeout=timeout) if done[0] not in (0, 124, 125) and other_git() else done


def _git_once(*args: str, timeout: float = GIT_TIMEOUT_S) -> tuple[int, str, str]:
    try:
        if args[0] == "fetch":
            with declared_way():
                return _git_run(way_out_env("`nerva update repair` names what is damaged"), *args, timeout=timeout)
        return _git_run(_git_env(), *args, timeout=timeout)
    except NoWayOut as exc:
        return 125, "", str(exc)


def _git_run(env: dict[str, str], *args: str, timeout: float) -> tuple[int, str, str]:
    try:
        done = subprocess.run(_git_argv(*args), cwd=repo_root(), capture_output=True, text=True,  # nosec B603 B607
                              timeout=timeout, env=env, check=False)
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


def _container() -> tuple[str, str]:
    """The container this hub runs in, for :mod:`agents.core.install_method`; an unknown host is no claim."""
    try:
        from agents.core.host_identity import identity

        return identity().container, identity().container_evidence
    except Exception:  # noqa: BLE001 — an unknown host is not a container claim
        logger.debug("host identity unavailable", exc_info=True)
        return "", ""


def _install_kind() -> str:
    """``container``, ``git`` or ``not_git``: what the updater can do. :func:`installed` says more."""
    method, _ = install_method.method_of(repo_root(), container=_container())
    return method if method in ("container", "git") else "not_git"


def installed() -> install_method.Install:
    """H623 — how this copy was installed, with the commands that update and repair it."""
    from agents.core.paths import data_root

    return install_method.detect(repo_root(), container=_container(), data=data_root())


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
    if install == "git" and not trust["configured"]:
        reasons.append("no trusted signature key or pinned commit is configured, so no commit can be "
                       "verified: pin one first (`nerva update trust`), or update by hand (docs/UPGRADE.md)")
    in_flight = hub_update_apply.current()
    body["in_progress"] = hub_update_apply._in_progress(in_flight) if in_flight else None
    last = hub_update_apply.receipts(1)
    body["last_receipt"] = hub_update_apply._public(last[-1]) if last else None
    body["lock"] = hub_update_apply.lock_status()
    if in_flight:
        reasons.append("an update or rollback is in progress")
    elif kept := hub_update_apply._kept_from(body["lock"]):
        reasons.append(kept)
    how = installed()
    body["install_method"] = how.to_dict()
    if install != "git":
        reasons.append("a container is updated by building or pulling a new image, not from inside it"
                       if install == "container" else how.why_not())
        body["apply_refused"] = reasons
        return body
    code, branch, _ = _git("rev-parse", "--abbrev-ref", "HEAD")
    body["branch"] = branch if code == 0 and branch != "HEAD" else None
    if code == 0 and branch == "HEAD":
        reasons.append("the checkout is on no branch, so nothing can move it forward: switch to one first")
    code, commit, _ = _git("rev-parse", "--short=12", "HEAD")
    body["commit"] = commit if code == 0 else None
    code, status, _ = _git("status", "--porcelain", "--untracked-files=no")
    body["dirty"] = bool(status) if code == 0 else None
    followed, unusable = {"source": "owner", "label": None, "ref": None, "branch": None}, None
    try:
        followed = hub_update_apply.tracked()
    except hub_update_apply.UpdateRefused as exc:
        unusable = exc.detail
    body["follows"] = {key: followed.get(key) for key in ("source", "label", "set_at", "set_by")}
    stands = {}
    if followed["ref"]:
        body["upstream"] = followed["label"]
        stands = _stands_against(followed["ref"])
        body.update(stands)
        age = _fetched_age()
        body["fetched_seconds_ago"] = None if age is None else round(age)
    body["channel"] = {
        "name": followed["branch"] if followed["source"] == "owner" else body["branch"],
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
    elif unusable:                       # a pinned commit needs no branch to come from
        reasons.append(unusable)
    elif not followed["ref"]:
        reasons.append("the branch tracks no upstream")
    elif stands.get("newer") is False:
        reasons.append("nothing to apply: the checkout is not behind its upstream as of the last fetch")
    elif target["commit"] is None:
        reasons.append(f"{followed['label']} is not in this checkout: check now, or choose another branch")
    elif stands.get("newer") is None:
        reasons.append(f"the checkout has commits that {followed['label']} does not contain; nothing is ever reset "
                       "to make them fit, so there is no update to follow")
    if trust["configured"] and target["commit"] and target["signature"] != "verified":
        reasons.append(f"the target {target['commit'][:12]} is not verified against the pinned trust "
                       f"({target.get('reason') or 'unverified'})")
    if body["restart"] != "self":
        reasons.append("this hub cannot restart itself, so the new code could not be checked after the update")
    body["apply_refused"] = reasons
    body["can_apply"] = not reasons
    return body


def _stands_against(ref: str) -> dict:
    """``{"behind", "ahead", "newer", "shallow"}`` of the checkout against *ref*. In a clone that does not
    hold the whole history a count would be made up, so it is None unless it is certainly zero.
    ``newer``: *ref* holds an update (True), nothing newer (False), or went another way (None)."""
    out: dict[str, Any] = {"behind": None, "ahead": None, "newer": None, "shallow": None}
    if _git("rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}")[0] != 0:
        return out
    code, said, _ = _git("rev-parse", "--is-shallow-repository")
    out["shallow"] = said != "false" if code == 0 else None
    contains = _git("merge-base", "--is-ancestor", ref, "HEAD")[0] == 0      # HEAD holds all of it
    follows = _git("merge-base", "--is-ancestor", "HEAD", ref)[0] == 0
    out["newer"] = False if contains else True if follows else None
    if out["shallow"] is False:
        code, counts, _ = _git("rev-list", "--left-right", "--count", f"HEAD...{ref}")
        parts = counts.split() if code == 0 else []
        if len(parts) == 2 and all(p.isdigit() for p in parts):
            out["ahead"], out["behind"] = int(parts[0]), int(parts[1])
    else:
        out["behind"], out["ahead"] = 0 if contains else None, 0 if follows else None
    return out


# ── actions, followed by the HUD ───────────────────────────────────────

def _touch() -> None:
    """Something a follower shows changed (call with ``_LOCK`` held)."""
    global _VERSION
    _VERSION += 1


def _register(record: dict) -> None:
    """Keep *record* as the newest action (call with ``_LOCK`` held)."""
    _ACTIONS[record["id"]] = record
    if record["id"] in _ORDER:
        _ORDER.remove(record["id"])
    _ORDER.append(record["id"])
    while len(_ORDER) > MAX_ACTIONS:
        _ACTIONS.pop(_ORDER.popleft(), None)
    _touch()


def _record(action_id: str, kind: str, started_at: float) -> dict:
    return {"id": action_id, "kind": kind, "status": "running", "started_at": started_at,
            "ended_at": None, "lines": [], "dropped": 0, "phase": None, "result": None}


def _new_action(kind: str) -> dict | None:
    with _LOCK:
        # An action taken up after a restart only reports; it holds nothing back.
        if any(a["status"] == "running" and not a.get("adopted") for a in _ACTIONS.values()):
            return None
        record = _record(uuid.uuid4().hex[:16], kind, time.time())
        _register(record)
        return record


def _log(record: dict, line: str) -> None:
    """Add a line. A full log drops its oldest line and counts it: how an action ended is
    never the part that is missing."""
    with _LOCK:
        lines = record["lines"]
        lines.append(clean_line(line))
        if len(lines) > MAX_LOG_LINES:
            del lines[0]
            record["dropped"] = record.get("dropped", 0) + 1
        _touch()


def _finish(record: dict, status: str, result: dict | None = None) -> None:
    with _LOCK:
        record["status"] = status
        record["ended_at"] = time.time()
        record["result"] = result
        crossing = status == "failed" and record.pop("crossing", None)
        _touch()
    if crossing:   # it was not stopped after all: the next start has nothing to take up
        _drop_carried()


@contextmanager
def ends_on_error(record: dict):
    """An error in the work of *record* ends the action too: its log never waits for good."""
    try:
        yield
    except Exception as exc:
        _log(record, f"{record['kind']} stopped by an error ({type(exc).__name__}); the server log has the details")
        _finish(record, "failed", {"result": "error"})
        raise


def note_phase(action_id: Any, phase: str) -> None:
    """The step an update or a rollback is at, for the page that follows it."""
    with _LOCK:
        record = _ACTIONS.get(action_id) if isinstance(action_id, str) else None
        if record is not None:
            record["phase"] = phase
            _touch()


def action(action_id: str) -> dict | None:
    with _LOCK:
        record = _ACTIONS.get(action_id)
        return None if record is None else {**record, "lines": list(record["lines"])}


def _view(record: dict) -> dict:
    """*record* as the HUD shows it (call with ``_LOCK`` held). The hub that asked for its own
    stop has done its part, but the action is not over: it is running until the hub that
    starts next has said how it went."""
    out = {**record, "lines": list(record["lines"])}
    out["reporting"] = bool(out.pop("adopted", None))   # it holds no other action back (_new_action)
    if out.pop("crossing", None) and record["status"] != "failed":
        out.update(status="running", phase="restarting", ended_at=None)
    return out


def view(action_id: str) -> dict | None:
    with _LOCK:
        record = _ACTIONS.get(action_id)
        return None if record is None else _view(record)


def version() -> int:
    """Changes with every change :func:`snapshot` could show."""
    return _VERSION


def stop_followers() -> None:
    """The server drains: the pages following an action are let go (they come back)."""
    global _STOPPING
    _STOPPING = True


def stopping() -> bool:
    """Whether this hub is about to stop: a follower gets the last lines and is let go."""
    from agents.core import hub_restart

    return _STOPPING or hub_restart.requested() is not None


def snapshot() -> dict | None:
    """The action a page should show now: the one under way, else the last one when it ended
    recently, else None."""
    with _LOCK:
        for action_id in reversed(_ORDER):
            shown = _view(_ACTIONS[action_id])
            if shown["status"] == "running":
                return shown
        if not _ORDER:
            return None
        last = _view(_ACTIONS[_ORDER[-1]])
        return last if time.time() - (last["ended_at"] or 0) < RECENT_S else None


# ── an action that goes on in the hub that starts next (H160) ───────────────────

def _carried_file() -> Path:
    from agents.core.paths import data_root

    return data_root() / "update" / "action.json"


def _drop_carried() -> None:
    with suppress(OSError):
        _carried_file().unlink(missing_ok=True)


def carry_over(record: dict) -> None:
    """Write *record* down for the hub that starts next, just before this one is asked to
    stop. A disk that refuses it is said in the log; it never holds the restart."""
    with _LOCK:
        record["crossing"] = True
        row = {"id": record["id"], "kind": record["kind"], "started_at": record["started_at"],
               "stopped_at": time.time(), "lines": list(record["lines"]), "dropped": record.get("dropped", 0)}
        _touch()
    path = _carried_file()
    tmp = path.with_name(f".action.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(row, sort_keys=True), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        with suppress(OSError):
            tmp.unlink()
        _log(record, f"this log ends here: it could not be kept for the next start ({type(exc).__name__})")


def _read_carried() -> dict | None:
    """The restart the previous hub stopped for, or None; a file that is not one is dropped."""
    try:
        row = json.loads(_carried_file().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        row = None
    numbers = (int, float)
    if (isinstance(row, dict) and _ACTION_ID.fullmatch(str(row.get("id")))
            and row.get("kind") == "restart" and isinstance(row.get("lines"), list)
            and all(isinstance(row.get(key), numbers) and not isinstance(row.get(key), bool)
                    and 0 <= row[key] < 1e11
                    for key in ("started_at", "stopped_at"))):
        return row
    _drop_carried()
    return None


def adopt(action_id: Any, kind: str, *, lines: Any = (), started_at: Any = None, dropped: Any = 0) -> dict | None:
    """Take up, in this hub, an action another hub started. It reports and holds nothing back
    (:func:`_new_action`). None for an id that is not an action's."""
    if not isinstance(action_id, str) or not _ACTION_ID.fullmatch(action_id):
        return None
    record = _record(action_id, kind, started_at if isinstance(started_at, (int, float)) else time.time())
    kept = [clean_line(line) for line in lines or () if isinstance(line, str)]
    record["lines"] = kept[-MAX_LOG_LINES:]
    record["dropped"] = (dropped if type(dropped) is int and dropped > 0 else 0) + len(kept) - len(record["lines"])
    record["adopted"] = True
    with _LOCK:
        _register(record)
    return record


def live(action_id: Any) -> dict | None:
    """The record of a running action, to log to, or None."""
    with _LOCK:
        record = _ACTIONS.get(action_id) if isinstance(action_id, str) else None
        return record if record is not None and record["status"] == "running" else None


def left_to_owner(action_id: Any) -> None:
    """The action waits for a start the owner makes, and is not running until then. The hub
    that starts next takes it up again and ends it with the receipt's result."""
    record = live(action_id)
    if record is None:
        return
    note_phase(action_id, "restart_needed")
    if record.get("adopted"):   # one of this hub's own is ended by the code that runs it
        _finish(record, "failed", {"result": "restart_needed"})


def settle(action_id: Any, result: str, good: bool) -> None:
    """End an adopted action with its receipt's result. One of this hub's own is ended by the
    code that runs it."""
    record = live(action_id)
    if record is None or not record.get("adopted"):
        return
    _log(record, f"{record['kind']} {result.replace('_', ' ')}")
    _finish(record, "ok" if good else "failed", {"result": result})


def resume_after_restart(probe: Any = None, *, wait: float = READY_WAIT_S, poll: float = 0.5,
                         sleep: Any = time.sleep, background: bool = True) -> dict | None:
    """Called once by the hub's start: take up the restart the previous hub stopped for and end
    it when this hub answers ``/readyz`` ready, or say that it did not."""
    row = _read_carried()
    if row is None:
        return None
    record = adopt(row["id"], row["kind"], lines=row["lines"], started_at=row["started_at"],
                   dropped=row.get("dropped"))
    if record is None:
        return None
    from agents import __version__

    away = max(0.0, time.time() - row["stopped_at"])
    code, commit, _ = _git("rev-parse", "--short=12", "HEAD")
    _log(record, f"Nerva started again {_span(away)} later: version {__version__}"
                 + (f", commit {commit}" if code == 0 else ""))
    if away > CARRY_MAX_S:
        _log(record, "this start came too long after the stop to be the restart's own: "
                     "Nerva did not come back by itself")
        _drop_carried()
        _finish(record, "failed", {"requested": True, "restarted": False})
        return record
    note_phase(record["id"], "starting")
    if probe is None:
        from agents.core.hub_update_apply import http_probe

        probe = http_probe

    def _until_ready() -> None:
        end = time.monotonic() + wait
        while True:
            try:
                ready = bool((probe() or {}).get("ready"))
            except Exception:  # noqa: BLE001 — not answering yet is "not ready"
                ready = False
            if ready or time.monotonic() >= end:
                break
            sleep(poll)
        _log(record, "ready: Nerva is back" if ready else
             f"Nerva started but did not report ready within {_span(wait)}: `nerva doctor` checks why")
        _drop_carried()
        _finish(record, "ok" if ready else "failed", {"requested": True, "restarted": ready})

    if background:
        threading.Thread(target=_until_ready, name="hub-restart-ready", daemon=True).start()
    else:
        _until_ready()
    return record


def _span(seconds: float) -> str:
    whole = round(seconds)
    if whole < 120:
        return f"{whole} s"
    return f"{whole // 60} min" if whole < 7200 else f"{whole // 3600} h"


def _remote_of(upstream: str | None) -> str | None:
    if not upstream or "/" not in upstream:
        return None
    remote = upstream.split("/", 1)[0]
    return remote if _REMOTE.match(remote) else None


def _run_fetch(record: dict, where: dict) -> None:
    from agents.core import hub_update_apply

    remote = where["remote"]
    _log(record, f"$ git fetch --prune {remote}" + (f" {where['branch']}" if where["source"] == "owner" else ""))
    code, out, err = _git(*hub_update_apply.fetch_args(where), timeout=FETCH_TIMEOUT_S)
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
    behind, ahead = ("unknown" if after.get(key) is None else after[key] for key in ("behind", "ahead"))
    _log(record, f"behind {behind} · ahead {ahead} · upstream {after.get('upstream')}")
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
    from agents.core import hub_update_apply

    try:
        where = hub_update_apply.tracked()
    except hub_update_apply.UpdateRefused as exc:
        return None, exc.code
    remote = where["remote"]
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
    threading.Thread(target=_run_fetch, args=(record, where), name="hub-update-fetch", daemon=True).start()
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

    Only a missing file is no halt, as in the kill switch's own loader;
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
            kill_switch: Any = None, gate: Callable[..., str | None] | None = None,
            ) -> tuple[dict | None, str | None]:
    """Ask the running hub to restart, shortly after the answer leaves: ``(action, None)``,
    ``(None, "manual")`` when this process cannot restart itself, or ``(None, reason)`` with
    :func:`restart_halt`'s reason while a stop is engaged (H084). The delayed step reads the
    stops again, so a stop engaged after the answer left still holds the restart.

    *gate* is asked at the same two moments, after the stops: it answers None to let the
    restart go on, or the reason to refuse it (H160: the Action Kernel's verdict)."""
    from agents.core import hub_restart

    if not hub_restart.available():
        return None, "manual"
    held = restart_halt(kill_switch)
    if held is None and gate is not None:
        held = gate()
    if held is not None:
        return None, held
    record = _new_action("restart")
    if record is None:
        return None, "action_running"
    _log(record, "restart requested; the hub stops serving, then starts again")
    if getattr(gate, "note", None):
        _log(record, gate.note)

    def _go() -> None:
        held = restart_halt(kill_switch)
        if held is None and gate is not None:
            held = gate(final=True)
        if held is not None:
            logger.warning("hub restart held after it was accepted: %s", held)
            _log(record, f"not restarted: {held}")
            _finish(record, "failed", {"requested": False, "refused": held})
            return
        _log(record, "stopping: requests in progress finish first")
        carry_over(record)
        requested = hub_restart.request(reason)
        if not requested:
            _log(record, "not restarted: this hub cannot restart itself")
        _finish(record, "ok" if requested else "failed", {"requested": requested})

    timer = threading.Timer(RESTART_DELAY_S, _go)
    timer.daemon = True
    timer.start()
    return action(record["id"]), None


def reset_for_tests() -> None:
    global _STOPPING
    _STOPPING = False
    with _LOCK:
        _ACTIONS.clear()
        _ORDER.clear()
        _touch()
    _UNREADABLE.clear()


__all__ = ["RESTART_CONFIRM", "RESTART_HALT_SCOPE", "action", "adopt", "carry_over", "check", "clean_line",
           "ends_on_error", "halt_on_disk", "left_to_owner", "live", "note_phase", "repo_root", "restart",
           "restart_halt", "restart_mode", "resume_after_restart", "settle", "snapshot", "start_fetch",
           "stop_followers", "stopping", "version", "view"]
