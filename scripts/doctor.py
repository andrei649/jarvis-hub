"""``python scripts/doctor.py`` — the install check-up, one named reason per check.

The bootstrap (``scripts/bootstrap.py``) *makes* an install; the doctor *proves* it is
still healthy, in the same vocabulary, without changing anything on disk. It is the
first thing to run when "Nerva does not start", and the thing a bug report pastes.

Checks (``DoctorReport.checks``; each row is ``{name, status, reason, detail}``, plus
``data`` when a check has rows to show, as ``config_sources`` does):

==================  =========  ==========================================================
name                severity   what a red row means
==================  =========  ==========================================================
python              required   interpreter below the 3.12 floor (``python_too_old:3.11<3.12``)
venv                required   no ``.venv`` interpreter, or one that does not start (the Python it
                               was made with is gone). A container or the packaged app has none
packages            required   a package of ``requirements-beta.lock`` is missing or damaged in the
                               hub's interpreter, read as files (H623); ``warn`` when only
                               versions differ (an ``--unlocked`` install)
locks_in_sync       required   a ``requirements*.lock`` is stale or missing for its ``.txt``
                               (same rule as ``scripts/lock_deps.sh --check``)
update_finished     required   an update was cut off (the detail names the step it was at);
                               warned while one is being applied
bind_is_loopback    required   ``JARVIS_HOST`` is set to a non-loopback address without a
                               token — ``boot_guards.assert_safe_bind`` would refuse to boot
data_root_writable  required   the runtime-data root cannot be created/written
install_method      advisory   H623: how this copy was installed (git checkout, release archive,
                               container, packaged app, Homebrew, winget), what showed it, whose
                               folder it is, the services that start it, and the commands that
                               update it. ``warn`` when no method fits (``unknown``) or an upgrade
                               by the package manager would delete data (``data_in_program_folder``)
runtimes            advisory   no local model runtime answers on loopback (reachability
                               only — a runtime that answers may not hold the model)
readyz              advisory   no server answering ``/readyz`` at the hub's address (not
                               started, not ready, or ``hub_url_invalid``)
running_hub         advisory   which hub answers at that address (D13): its revision, port,
                               profile, process id and who started it; warns when it runs
                               another revision, interface build, profile or data folder
                               than this checkout and shell (an old preview left running)
runtime_resolves    advisory   the route a Jarvis turn takes does not resolve to a usable
                               model (``configured_not_resident``, ``route_unselected``,
                               ``residency_unknown``, and for a cloud route a key its
                               provider refused — ``cloud_auth_failed``, ``cloud_forbidden``,
                               ``cloud_unreachable`` … (H380)) — read from the running hub; with
                               no ready hub it is ``skip`` (``skipped:hub_down``), never ok
provider_keys       advisory   ``skip`` unless ``--providers`` asked for it (H008). Then the
                               running hub asks every configured provider, with one free
                               request per key and nothing generated, whether it
                               accepts the key; each key is a line with what happened and what
                               to do. ``fail`` (exit 1: the owner asked) when a provider refused
                               a key or did not answer (``failing:<n>``; a key two rows read is
                               asked about and counted once) or the hub could not be
                               asked; ``warn`` when some could only be named
                               (``not_checkable:<n>``, ``unverified:<n>``)
config_sources      advisory   informational: which layer supplied each configuration key
                               (process environment > repo .env > data-home .env, first
                               wins) and which .env values a higher layer overrides — names
                               only, never a value (H273). A hub variable is one row under
                               the ``JARVIS_`` name the hub reads; the row says when the
                               deprecated ``JARVIS_`` spelling supplied it (``NERVA_<X>`` is
                               preferred, RB-2), and the check is ``fail`` when one layer sets
                               both spellings to different values (``env_spelling_conflict``)
                               or builds a path or a credential from a ``${...}`` reference
                               to nothing (``env_reference_to_nothing``): the hub refuses to
                               start on each. A path written out as the filesystem root is a
                               ``warn`` (``env_root_path``): the hub starts on it, loudly.
                               Read from the running hub when it
                               answers (asked without a credential first; the admin token
                               follows a refusal only to a hub on this machine), else
                               predicted from this shell; warns when it withholds a .env name
                               that may be value material (a mis-quoted multi-line value),
                               which it never prints
model_roles         advisory   informational: the H277 model roles (main, deep, vision, video,
                               approval_judge), one line each — ``provider/model (local|remote,
                               policy) [source]`` or ``off (reason)`` — read from the environment
                               only, offline; warns on a provider id a role cannot use
                               (``role_provider_unknown`` / ``role_provider_unsupported``), a
                               legacy variable a ``JARVIS_ROLE_*`` name shadows, or an ignored
                               ``JARVIS_ROLE_MAIN_*`` / deep provider variable. Never a key
task_mediation      advisory   DRA-59: would signed task mediation (``JARVIS_TASK_MEDIATION``)
                               work here? The mode, the Action Kernel, the signing key, the head
                               file, waiting tasks and cards that would be refused, and request
                               kinds that cannot be signed; one line per fix. Read from this
                               shell, the .env files and copies in memory of the task and job
                               databases. ``ok`` while the mode is ``off`` (the line still says
                               what ``enforce`` would meet); ``warn`` (``not_ready:…``) in
                               ``hold`` or ``enforce``; ``fail`` (``mode_unreadable``) when the
                               hub would refuse to start on the value
smoke               advisory   the install smoke (only with ``--smoke``; ~30s) failed
data_root_private   advisory   on Windows, the runtime-data root DACL grants access beyond
                               this user, SYSTEM and Administrators (``--fix-acl`` repairs it)
                               and in WSL, the data lies on a drive of Windows
host_resources      advisory   this computer (or its container) is short of memory, or a
                               disk Nerva uses is nearly full (D14); read here, so it
                               also answers while the hub is down
ocr                 advisory   a part is missing that Workspace reads scanned PDFs with: the
                               packages ``pypdfium2`` and ``pytesseract`` in the hub's
                               interpreter, the ``tesseract`` program, a language of
                               ``NERVA_WORKSPACE_OCR_LANG`` (Windows: its own reader will do)
ai_graph            advisory   checkout ``docs/ai_graph.json`` structural snapshot drift vs
                               ``scripts/ai_graph.py verify-fast`` (skipped when absent)
no_compromised_pkg  advisory   a release on the known-compromised list (``dep_audit.ADVISORIES``)
                               is installed in the hub's interpreter (H500): ``<root>/.venv``,
                               read as files when another interpreter runs the doctor. The row
                               names it, the steps and ``--ack <id>``, which stops the hub's
                               start-up warning; acknowledged, it stays ``warn`` while installed;
                               ``skip`` when it cannot tell (no hub venv, packages it cannot
                               read), never ok
host_not_root       advisory   the hub runs as root, or elevated on Windows (H501)
sshd_no_passwords   advisory   sshd accepts passwords, by its own reading of sshd_config and
                               its Include files (absent is the sshd default, yes) (H501)
container_storage   advisory   in a container, the data root is not on a volume or bind
                               mount (H501); each host row says the fix, and is ``skip``
                               when it cannot tell, never ok
==================  =========  ==========================================================

The hub's address is the one ``nerva status`` reads (``hub_url``: ``NERVA_HUB_URL``, else
``JARVIS_HOST``/``JARVIS_PORT``, default ``http://127.0.0.1:8080``); ``readyz``,
``runtime_resolves`` and ``config_sources`` share it, and every request to it goes through
``hub_open``, which never follows a redirect and never goes through a proxy to a hub on
this machine — so what answered ``/readyz`` is what the credential reaches. The admin
credential goes only to a hub on this machine, decided by its address rather than its
spelling: ``config_sources`` sends it only after the route refused the request without it,
``runtime_resolves`` only when no user token is set (H273 second and third reviews, A1).

``runtime_resolves`` is the strict check (Hermes ``setup.runtime_check``, ledger H242):
``runtimes`` proves something listens, this proves the configured route is runnable. It
reads the ``model`` block of ``GET /api/onboarding/command-center`` — the hub's own
``select_backend`` + residency verdict (``agents/core/routers/onboarding._model_snapshot``)
— with one credential when set: ``JARVIS_USER_TOKEN``, else ``JARVIS_ADMIN_TOKEN`` to a hub
on this machine (the route is user-guarded; the admin token is never sent when a user token
will do, nor to another machine). One GET;
it starts, loads and uploads nothing. It is ``ok`` only on ``ready: true`` naming the
route, provider and model; a reply it could not read is ``hub_unreachable`` /
``malformed_reply`` / ``needs_token`` / ``command_center_status:<code>``, never a pass.

Exit status: 0 when every *required* check is ok, 1 otherwise. Advisory failures are
reported as ``warn`` and never fail the run (``provider_keys`` alone can, and only with
``--providers``) — a doctor that reds on "server not started"
would be noise, not signal. ``--json`` prints the whole report.

Every failed or warned row links the section of ``docs/TROUBLESHOOTING.md`` that names
its fix (``help_for``: a ``see …`` line, ``help`` in ``--json``), H631 — the symptom
table, the recovery sequence, the local-model-server failure modes or the "feels dumber"
checklist. A row whose fix depends on how Nerva was installed also carries the exact
commands for this copy: ``fix`` lines, ``data.fix`` in ``--json`` (H623).

Stdlib-only, like the bootstrap: the doctor must run in a broken install.

``--local-pilot`` checks only prerequisites on this machine's already-running hub:
the shared local model inventory, fallback setting and MCP tools/list. It performs
no inference, memory query, install write probe or cloud-route probe. Exit 0 proves
only these metadata checks, not an actual client or generated answer. It cannot
accompany --smoke.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import http.client
import importlib.machinery
import importlib.util
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess  # nosec B404 - fixed argv only (System32/icacls.exe for --fix-acl on Windows)
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import bootstrap, update_repair  # noqa: E402

LOCK_SOURCES = ("requirements.txt", "requirements-beta.txt", "requirements-dev.txt")
LOCK_HEADER = "# source-sha256: "
READYZ_PATH = "/readyz"
COMMAND_CENTER_PATH = "/api/onboarding/command-center"
PROVIDER_PROBE_PATH = "/api/admin/llm/providers/probe"
VOICE_CAPABILITIES_PATH = "/api/voice/capabilities"
# Mirrors ``agents.cli.client.WILDCARD_HOSTS`` (a bind address is dialled over loopback).
WILDCARD_HOSTS = frozenset({"0.0.0.0", "::", "[::]"})  # nosec B104 — compared against, never bound

# Mirrors ``agents.core.boot_guards._LOOPBACK_HOSTS`` — kept local so the doctor stays
# stdlib-only; ``tests/test_doctor.py`` pins the two sets equal so they cannot drift.
LOOPBACK_HOSTS = frozenset({"", "127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"})

REQUIRED = ("python", "venv", "packages", "locks_in_sync", "update_finished", "bind_is_loopback", "data_root_writable")
ADVISORY = ("install_method", "runtimes", "readyz", "running_hub", "runtime_resolves", "provider_keys", "voice", "config_sources", "model_roles",
            "task_mediation", "smoke",
            "data_root_private", "host_resources", "ocr", "search_indexes", "ai_graph", "no_compromised_pkg",
            "way_out", "host_not_root", "sshd_no_passwords", "container_storage")

OK, FAIL, WARN, SKIP = "ok", "fail", "warn", "skip"

# Mirrors ``agents.core.llm.provider_report.STATES`` (the doctor stays stdlib-only);
# ``tests/test_h008_provider_doctor.py`` pins the two equal.
PROVIDER_STATES = ("working", "failed", "unverified", "not_checkable", "same_key", "not_configured", "no_key_needed")

# H631 — where a red row's fix is written down: the section (its heading anchor) of the
# user troubleshooting guide. The host rows carry their own fix and are not listed;
# ``tests/test_troubleshooting_docs.py`` pins every anchor to a real heading.
TROUBLESHOOTING_DOC = "docs/TROUBLESHOOTING.md"
HELP_SECTIONS = {
    "python": "recovery-sequence",
    "venv": "recovery-sequence",
    "packages": "recovery-sequence",
    "install_method": "symptom-cause-fix",
    "locks_in_sync": "recovery-sequence",
    "update_finished": "symptom-cause-fix",
    "bind_is_loopback": "symptom-cause-fix",
    "data_root_writable": "symptom-cause-fix",
    "runtimes": "local-model-servers",
    "readyz": "recovery-sequence",
    "running_hub": "symptom-cause-fix",
    "runtime_resolves": "local-model-servers",
    "provider_keys": "provider-keys",
    "voice": "symptom-cause-fix",
    "config_sources": "symptom-cause-fix",
    "model_roles": "my-agent-feels-dumber",
    "task_mediation": "symptom-cause-fix",
    "smoke": "recovery-sequence",
    "data_root_private": "symptom-cause-fix",
    "host_resources": "symptom-cause-fix",
    "ocr": "symptom-cause-fix",
    "ai_graph": "symptom-cause-fix",
    "search_indexes": "symptom-cause-fix",
    "no_compromised_pkg": "symptom-cause-fix",
    "way_out": "symptom-cause-fix",
    # `--local-pilot` rows (#1254)
    "hub": "local-pilot-check",
    "local_model": "local-pilot-check",
    "fallback_policy": "local-pilot-check",
    "mcp_memory": "local-pilot-check",
}
# runtime_resolves reasons about the local model server itself — the Ollama / LM Studio
# tables name each. Every other reason (a cloud key, a credential, the hub's address or
# reply, an unchosen or unresolved route, a router that did not start, a reason the hub
# did not report — or one added later) is a row of the symptom table (review-H631).
_LOCAL_SERVER_REASONS = frozenset({
    "provider_offline", "configured_not_resident", "inventory_unavailable", "residency_unknown",
})


@dataclass
class Check:
    name: str
    status: str
    reason: str
    detail: str = ""
    data: dict = field(default_factory=dict)


@dataclass
class DoctorReport:
    ok: bool
    root: str
    checks: list = field(default_factory=list)

    def by_name(self) -> dict:
        return {c.name: c for c in self.checks}

    def to_dict(self) -> dict:
        checks = []
        for c in self.checks:
            row = asdict(c)
            if not row.get("data"):
                row.pop("data", None)  # only a check with a table carries one (config_sources)
            if help_for(c):
                row["help"] = help_for(c)  # H631: where the fix is written down
            checks.append(row)
        return {"ok": self.ok, "root": self.root, "checks": checks}


def help_for(check: Check) -> str:
    """The guide section a failed or warned row links (``docs/TROUBLESHOOTING.md#…``),
    else ``""``: an ok row has nothing to fix, a skipped one did not run."""
    if check.status not in (FAIL, WARN):
        return ""
    section = HELP_SECTIONS.get(check.name)
    if check.name == "runtime_resolves" and check.reason not in _LOCAL_SERVER_REASONS:
        section = "symptom-cause-fix"
    return f"{TROUBLESHOOTING_DOC}#{section}" if section else ""


def _result(name: str, ok: bool, reason: str, detail: str = "") -> Check:
    if ok:
        return Check(name, OK, reason, detail)
    return Check(name, FAIL if name in REQUIRED else WARN, reason, detail)


# ── individual checks ──────────────────────────────────────────────
def check_python(version_info=None) -> Check:
    ok, reason = bootstrap.check_python(version_info)
    return _result("python", ok, reason)


def check_venv(root: Path, how=None) -> Check:
    """Is there an interpreter in ``.venv``, and does it start? It is started without ``site``
    (``-I -S``), so no package and no ``.pth`` file of the venv runs."""
    target = bootstrap.venv_python(root)
    if how is not None and how.method in ("container", "packaged") and not target.exists():
        return _result("venv", True, f"not_used:{how.method}", "it brings its own Python")
    if target.exists():
        why = "" if _is_this_python(root) else bootstrap.python_problem(target)
        return _result("venv", False, "venv_broken", why) if why else _result("venv", True, "venv_ok", str(target))
    if os.path.islink(target):            # the link is there and what it points to is not
        return _result("venv", False, "venv_broken", f"{target} points to a Python that is gone")
    return _result("venv", False, "venv_missing", f"no Python at {target}")


def _is_this_python(root: Path) -> bool:
    try:
        return os.path.samefile(sys.prefix, Path(root) / bootstrap.VENV_DIR)
    except OSError:
        return False


def check_packages(root: Path, venv: Check, how=None) -> Check:
    """H623 — are the packages of the lock in the hub's interpreter, whole? Read as files, as pip
    recorded them: an install that was cut off, or a file that went missing, still "has" a venv."""
    own = how is not None and how.method == "container" and venv.reason.startswith("not_used")
    if venv.status != OK or (venv.reason.startswith("not_used") and not own):
        return Check("packages", SKIP, "no_environment", "see the venv row" if venv.status != OK else "part of the app")
    try:
        lock = (root / bootstrap.LOCK_FILE).read_text(encoding="utf-8")
        where = {} if own else _hub_packages(root)
        bad = update_repair.package_problems(lock, where.get("path"))
    except (OSError, UnicodeDecodeError) as exc:
        return Check("packages", SKIP, "lock_unreadable", type(exc).__name__)
    if where.get("gap"):
        return Check("packages", SKIP, "hub_packages_partly_read", where["gap"])
    if not bad:
        return _result("packages", True, "packages_ok", f"as {bootstrap.LOCK_FILE} pins them")
    shown = ", ".join(f"{name} ({what})" for name, what in sorted(bad.items())[:8]) + (", ..." if len(bad) > 8 else "")
    if all(what.startswith("version") for what in bad.values()):
        return Check("packages", WARN, "versions_differ", f"{len(bad)} not as {bootstrap.LOCK_FILE} pins them: {shown}")
    return _result("packages", False, "packages_incomplete", f"{len(bad)} not as {bootstrap.LOCK_FILE} pins them: {shown}")


def _install_method_module():
    """``agents/core/install_method.py``, by its path when the package around it is damaged."""
    try:
        from agents.core import install_method

        return install_method
    except Exception:  # noqa: BLE001  (a broken install must still get its report)
        path = Path(__file__).resolve().parent.parent / "agents" / "core" / "install_method.py"
        spec = importlib.util.spec_from_file_location("_nerva_doctor_install_method", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module          # its dataclass looks its own module up
        spec.loader.exec_module(module)
        return module


def installed(root: Path, env=None):
    """How *root* was installed, or None when even the file that knows cannot be loaded."""
    try:
        data = resolve_data_root(root, env)
    except RuntimeError:
        data = None
    try:
        return _install_method_module().detect(root, env=os.environ if env is None else env, data=data)
    except Exception:  # noqa: BLE001  (a broken install must still get its report)
        return None


def check_install_method(how) -> Check:
    """H623 — how this copy was installed, and what updates it."""
    if how is None:
        return Check("install_method", WARN, "detector_unavailable",
                     "agents/core/install_method.py cannot be loaded: this copy is damaged")
    whose = {"user": "a user's own folder", "system": "a system folder", "container": "a container"}[how.scope]
    started = f"; started by {', '.join(unit['name'] for unit in how.services)}" if how.services else ""
    data = {"install": how.to_dict()}
    if how.method == "unknown":
        return Check("install_method", WARN, "unknown", how.evidence, data)
    if how.data_at_risk:
        data["fix"] = how.before_update
        return Check("install_method", WARN, "data_in_program_folder",
                     f"{how.method}: an upgrade replaces {how.root} and would delete {', '.join(how.data_at_risk)}", data)
    return Check("install_method", OK, how.method, f"{how.evidence}; {whose}{started}", data)


def _fix_for(check: Check, how, root: Path) -> list:
    """The commands that put a failed row right on this kind of install; empty when it does not
    depend on the install, or nothing certain is known."""
    if check.name == "python":
        get = {"nt": "winget install -e --id Python.Python.3.12"}.get(
            os.name, "brew install python@3.12" if sys.platform == "darwin" else "install Python 3.12 or newer "
            "with the package manager of this system (https://www.python.org/downloads/)")
        return [get, *how.install] if how.install else how.repair
    if check.name == "locks_in_sync":
        if how.method != "git":
            return [f"unpack the release archive of this version over {how.root} again (docs/UPGRADE.md)"] if how.method == "archive" else []
        names = [name for src, lock, why in lock_status(root) if why != "ok" for name in (src, lock)]
        return [f'git -C "{root}" checkout HEAD -- {" ".join(names)}']
    if check.name == "readyz" and check.reason == "server_not_running":
        return how.start
    if check.name == "update_finished" and check.reason != "update_cut_off":
        return []                          # one that runs is left alone
    return how.repair if check.name in ("venv", "packages", "update_finished", "smoke") else []


def add_fixes(checks: list, how, root: Path) -> None:
    """Give each failed or warned row the commands that fit how this copy was installed."""
    for check in checks if how is not None else []:
        if check.status in (FAIL, WARN) and "fix" not in check.data and (steps := _fix_for(check, how, root)):
            check.data["fix"] = list(steps)


def lock_status(root: Path, sources=LOCK_SOURCES) -> list:
    """Per-lock rows: ``(source, lock, reason)`` with reason ok/lock_missing/lock_stale."""
    rows = []
    for src_name in sources:
        src = root / src_name
        lock = root / (src_name[: -len(".txt")] + ".lock")
        if not src.exists():
            rows.append((src_name, lock.name, "source_missing"))
            continue
        if not lock.exists():
            rows.append((src_name, lock.name, "lock_missing"))
            continue
        want = hashlib.sha256(src.read_bytes()).hexdigest()
        have = ""
        with lock.open("r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith(LOCK_HEADER):
                    have = line[len(LOCK_HEADER):].strip()
                    break
        rows.append((src_name, lock.name, "ok" if want == have else "lock_stale"))
    return rows


def check_locks(root: Path) -> Check:
    rows = lock_status(root)
    bad = [f"{reason}:{lock}" for _src, lock, reason in rows if reason != "ok"]
    if bad:
        return _result("locks_in_sync", False, bad[0], ";".join(bad))
    return _result("locks_in_sync", True, "locks_ok", ",".join(lock for _s, lock, _r in rows))


def check_unfinished_update(root: Path, env=None) -> Check:
    """H695 — an update that was cut off, with the step it was at. The next start puts it right."""
    try:
        data = resolve_data_root(root, env)
    except RuntimeError:         # which folder is meant is not known: data_root_writable says why
        return Check("update_finished", WARN, "data_root_unknown", "not looked at: see the check of the data folder")
    record = update_repair.read_record(data / "update" / "current.json")
    if record is None or not update_repair.is_cut_off(record):
        return _result("update_finished", True, "no_update_cut_off")
    if update_repair._working(record.get("runner")):
        return Check("update_finished", WARN, "update_running", "an update is being applied now")
    return Check("update_finished", FAIL, "update_cut_off",
                 f"cut off while {record.get('interrupted_at') or update_repair.step_of(record)}: start Nerva again, or "
                 "stop it and run scripts/update_repair.py")


def check_bind(env=None) -> Check:
    env = os.environ if env is None else env
    host = env.get("JARVIS_HOST", "127.0.0.1").strip().lower()
    if host in LOOPBACK_HOSTS:
        return _result("bind_is_loopback", True, "loopback", host or "127.0.0.1")
    has_token = bool(env.get("JARVIS_USER_TOKEN", "").strip()
                     or env.get("JARVIS_ADMIN_TOKEN", "").strip())
    if has_token:
        return _result("bind_is_loopback", True, "non_loopback_with_token", host)
    return _result("bind_is_loopback", False, "non_loopback_without_token", host)


def resolve_data_root(root: Path, env=None) -> Path:
    """Where runtime data lives — ``agents.core.paths.data_root`` when importable, else
    the same precedence re-derived from the environment (broken-install fallback)."""
    source = os.environ if env is None else env
    try:
        from agents.core import env_alias
    except (ImportError, SyntaxError):
        raise RuntimeError("The runtime environment aliases cannot be resolved.") from None
    conflicts = env_alias.conflicts(source)
    if conflicts:
        raise RuntimeError(env_alias.conflict_message(conflicts))
    source = env_alias.normalized(source)
    try:
        from agents.core.paths import data_root
    except (ImportError, SyntaxError):
        if source.get("JARVIS_PROFILE", "").strip() not in ("", "default"):
            raise RuntimeError("The runtime path resolver is required for a named profile.") from None
        override = source.get("JARVIS_HOME", "").strip() or source.get("JARVIS_MEMORY_DIR", "").strip()
        if override:
            return Path(override).expanduser()
        user_home = source.get("JARVIS_USER_HOME", "").strip()
        if user_home:
            return Path(user_home).expanduser() / "memory"
        if getattr(sys, "frozen", False):
            return Path.home() / "Documents" / "Nerva" / "memory"
        return Path(root) / "memory_logs"
    return data_root(source)


def check_data_root(root: Path, env=None) -> Check:
    try:
        target = resolve_data_root(root, env)
    except RuntimeError as exc:
        return Check("data_root_writable", FAIL, "data_root_unresolved", str(exc))
    try:
        target.mkdir(parents=True, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".doctor-", dir=str(target))
        os.close(fd)
        os.unlink(probe)
    except OSError as exc:
        return _result("data_root_writable", False, "data_root_not_writable",
                       f"{target}: {exc.strerror or exc}")
    return _result("data_root_writable", True, "writable", str(target))


def _is_windows() -> bool:
    return os.name == "nt"


def _data_root_beside_wsl(root: Path, env=None) -> Check:
    """Under WSL a data folder on a drive of Windows has no file rights and no safe database locks (H626)."""
    try:
        from agents.core import wsl_paths

        if wsl_paths.running_under_wsl() and wsl_paths.on_windows_drive(target := str(resolve_data_root(root, env))):
            return _result("data_root_private", False, "data_root_on_windows_drive",
                           f"{target}; stop Nerva and move it to a folder of this Linux (docs/WINDOWS.md)")
    except (ImportError, SyntaxError, RuntimeError):      # a broken install, which other rows name
        pass
    return Check("data_root_private", SKIP, "skipped:not_windows", "Windows DACL check")


def check_data_root_private(root: Path, env=None) -> Check:
    """Windows DACL check on the runtime-data root: warns when another local account has
    allowing ACEs on the directory (so the settings lease refuses private-store writes)."""
    if not _is_windows():
        return _data_root_beside_wsl(root, env)
    try:
        target = resolve_data_root(root, env)
    except RuntimeError as exc:
        return Check("data_root_private", FAIL, "data_root_unresolved", str(exc))
    try:
        from agents.core.llm.providers.selection_lease_windows import (
            LeaseUnavailable,
            _close,
            _names_only_us,
            _open,
            _stamp,
        )
    except Exception as exc:  # noqa: BLE001 — broken install fallback
        return _result("data_root_private", False, "data_root_acl_unavailable", type(exc).__name__)
    try:
        handle = _open(target, 0x80 | 0x20000, directory=True)
    except LeaseUnavailable as exc:
        return _result("data_root_private", False, "data_root_acl_unavailable", f"{target}: {exc}")
    if handle is None:
        return Check("data_root_private", SKIP, "skipped:missing", f"{target} does not exist yet")
    try:
        _stamp(handle, directory=True)
        is_private = _names_only_us(handle)
    except LeaseUnavailable as exc:
        return _result("data_root_private", False, "data_root_acl_unavailable", f"{target}: {exc}")
    finally:
        _close(handle)
    if is_private:
        return _result("data_root_private", True, "private", str(target))
    return _result("data_root_private", False, "data_root_not_private",
                   f"{target}; run nerva doctor --fix-acl")


def fix_data_root_acl(root: Path = REPO_ROOT, env=None, *, runner=None) -> dict:
    """Restrict the runtime-data root directory DACL on Windows to the current user SID,
    SYSTEM, and Administrators without recursing (/T is forbidden so child files stay intact)."""
    try:
        target = resolve_data_root(root, env)
    except RuntimeError as exc:
        return {"ok": False, "status": FAIL, "path": None, "reason": "data_root_unresolved", "detail": str(exc)}
    if not _is_windows():
        return {"ok": True, "status": SKIP, "path": str(target),
                "reason": "skipped:not_windows", "detail": "Windows DACL repair is not needed on POSIX"}
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "status": FAIL, "path": str(target),
                "reason": "data_root_not_writable", "detail": str(exc.strerror or exc)}
    try:
        from agents.core.llm.providers.selection_lease_windows import (
            _PLACEHOLDERS,
            _TRUSTED,
            LeaseUnavailable,
            _close,
            _native,
            _open,
            _stamp,
        )
        handle = _open(target, 0x80 | 0x20000, directory=True)
        if handle is None:
            return {"ok": False, "status": FAIL, "path": str(target),
                    "reason": "data_root_acl_unavailable", "detail": "directory vanished"}
        foreign_sids: list[str] = []
        try:
            _stamp(handle, directory=True)
            native_tuple = _native()
            api = native_tuple[0]
            user_sid = api._current_sid()
            advapi, kernel = native_tuple[1], native_tuple[2]
            AceHeader, AclSize = native_tuple[4], native_tuple[5]
            if advapi is not None and kernel is not None and AceHeader is not None and AclSize is not None:
                import ctypes

                owner, dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
                if advapi.GetSecurityInfo(handle, 1, 0x1 | 0x4, ctypes.byref(owner), None,
                                          ctypes.byref(dacl), None, ctypes.byref(descriptor)) == 0:
                    try:
                        ours = _TRUSTED | _PLACEHOLDERS | {user_sid}
                        size = AclSize()
                        if dacl.value and advapi.GetAclInformation(
                            dacl, ctypes.byref(size), ctypes.sizeof(size), 2
                        ):
                            seen_sids: set[str] = set()
                            for idx in range(size.AceCount):
                                ace = ctypes.c_void_p()
                                if not advapi.GetAce(dacl, idx, ctypes.byref(ace)):
                                    continue
                                hdr = ctypes.cast(ace, ctypes.POINTER(AceHeader)).contents
                                if hdr.AceType == 0 and hdr.AceSize >= 16 and advapi.IsValidSid(ace.value + 8):
                                    sid_str = api._sid(ace.value + 8)
                                    if sid_str not in ours and sid_str not in seen_sids:
                                        seen_sids.add(sid_str)
                                        foreign_sids.append(sid_str)
                    finally:
                        if descriptor.value:
                            kernel.LocalFree(descriptor)
        finally:
            _close(handle)
    except (LeaseUnavailable, Exception) as exc:  # noqa: BLE001
        return {"ok": False, "status": FAIL, "path": str(target),
                "reason": "data_root_acl_unavailable", "detail": str(exc)}
    sys_root = Path(os.environ.get("SYSTEMROOT") or r"C:\Windows")
    icacls_exe = sys_root / "System32" / "icacls.exe"
    argv = [
        str(icacls_exe if icacls_exe.exists() else "icacls"),
        str(target),
        "/inheritance:r",
        "/grant:r",
        f"*{user_sid}:(OI)(CI)F",
        "*S-1-5-18:(OI)(CI)F",
        "*S-1-5-32-544:(OI)(CI)F",
    ]
    if foreign_sids:
        argv.append("/remove:g")
        argv.extend(f"*{sid}" for sid in foreign_sids)
    run_fn = runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, check=False))  # nosec B603
    proc = run_fn(argv)
    if getattr(proc, "returncode", 1) != 0:
        err = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
        return {"ok": False, "status": FAIL, "path": str(target),
                "reason": "icacls_failed", "detail": err or f"exit {proc.returncode}"}
    verify = check_data_root_private(root, env)
    return {
        "ok": verify.status == OK,
        "status": verify.status,
        "path": str(target),
        "reason": verify.reason,
        "detail": verify.detail,
    }


def check_way_out(env=None, *, dial=None) -> Check:
    """H281 — the declared way out: whether the proxy's address can be used and the proxy answers. Its
    address is not printed (it can hold a password), only the setting that names it."""
    try:
        from agents.core import outbound

        now = outbound.policy(env)
        said = outbound.describe(now)
    except Exception as exc:  # noqa: BLE001  (a broken install must still get its report)
        return Check("way_out", SKIP, "outbound_unavailable", type(exc).__name__)
    if now.problem:
        return Check("way_out", WARN, "proxy_unusable", f"{said}. The local model still works; see docs/PROXY.md")
    if not now.declared:
        return Check("way_out", OK, "straight", "no proxy is declared")
    parts = urllib.parse.urlsplit(now.https or now.http)
    try:
        (dial or socket.create_connection)((parts.hostname, parts.port), 3).close()
    except OSError:
        return Check("way_out", WARN, "proxy_silent", f"{said}, and it does not answer. The local model still "
                     "works; check that the proxy runs, or see docs/PROXY.md")
    return Check("way_out", OK, "through_proxy", said)


#: H501 — the host checks (agents/core/host_posture.py), under the doctor's own names.
HOST_CHECK_NAMES = {"root": "host_not_root", "sshd_passwords": "sshd_no_passwords",
                    "container_storage": "container_storage"}


def check_host_posture(root: Path, env=None, *, run=None) -> list:
    """The three read-only host checks: root, sshd passwords, container storage. A
    warning is advisory (it never fails the doctor); a check that could not tell is
    skipped with its reason, never shown as ok."""
    try:
        if run is None:
            from agents.core.host_posture import run_checks as run
        findings = run(resolve_data_root(root, env))
    except Exception as exc:
        return [Check(name, SKIP, "host_posture_unavailable", type(exc).__name__)
                for name in HOST_CHECK_NAMES.values()]
    out = []
    for finding in findings:
        name = HOST_CHECK_NAMES.get(finding.get("check"))
        if name is None:
            continue
        detail = finding.get("detail", "")
        if finding.get("status") == "ok":
            out.append(Check(name, OK, finding.get("reason", ""), detail))
        elif finding.get("status") == "warn":
            out.append(Check(name, WARN, finding.get("reason", ""),
                             f"{detail}; fix: {finding.get('fix', '')}" if detail else f"fix: {finding.get('fix', '')}"))
        else:
            out.append(Check(name, SKIP, finding.get("reason", "unknown"), detail))
    return out


def _venv_sees_base_packages(venv: Path) -> bool | None:
    """A venv's ``include-system-site-packages``, read as ``site`` reads it (absent: true);
    None when its ``pyvenv.cfg`` cannot be read."""
    try:
        text = (venv / "pyvenv.cfg").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip().lower() == "include-system-site-packages":
            return value.strip().lower() == "true"
    return True


def _hub_packages(root: Path) -> dict:
    """H500 — where the hub's own interpreter, ``<root>/.venv``, keeps its packages, as far as
    the doctor can read them. ``python scripts/doctor.py`` may run under another interpreter,
    whose packages say nothing about the hub's:

    * ``hub_interpreter`` — the doctor runs in that venv: this interpreter is read;
    * ``hub_venv`` — another interpreter runs the doctor: the venv's site-packages folders are
      read as files (nothing in the venv runs). ``gap`` says what that read cannot cover: no
      site-packages folder, or packages the venv also takes from its base interpreter;
    * ``not_hub_interpreter`` — there is no ``<root>/.venv``: only the interpreter running the
      doctor can be read, which says nothing about the hub's.
    """
    venv = Path(root) / bootstrap.VENV_DIR
    try:
        if os.path.samefile(sys.prefix, venv):
            return {"scope": "hub_interpreter", "where": str(venv), "gap": ""}
    except OSError:
        pass
    if not bootstrap.venv_python(root).exists():
        return {"scope": "not_hub_interpreter", "where": sys.executable,
                "gap": f"there is no hub venv at {venv}"}
    # the folder ``site`` adds for that venv, found by its layout instead of by running it
    found = ([venv / "Lib" / "site-packages"] if os.name == "nt"
             else sorted(venv.glob("lib*/python*/site-packages")))
    path: list[str] = []
    seen: set = set()
    for folder in found:
        try:
            same = folder.resolve()
        except OSError:
            continue
        if same not in seen and folder.is_dir():          # lib64 is often a link to lib
            seen.add(same)
            path.append(str(folder))
    base = _venv_sees_base_packages(venv)
    gap = ("" if path and base is False else
           f"no site-packages folder in {venv}" if not path else
           f"the pyvenv.cfg of {venv} cannot be read" if base is None else
           "the venv also takes packages from its base interpreter (include-system-site-packages)")
    return {"scope": "hub_venv", "where": str(venv), "path": path, "gap": gap}


def _hub_search(where: dict) -> dict:
    """The keyword that points ``dep_audit`` at the hub's venv, when the doctor reads it as files."""
    return {"path": where["path"]} if where["scope"] == "hub_venv" else {}


def _pinned_by(hit: dict) -> str:
    """Where a listed release is when it is not one of the hub's own packages."""
    return "" if hit.get("surface", "installed") == "installed" else f" (pinned by {hit['where']})"


def _read_in(hits: list, where: dict) -> str:
    """The hub's packages the row's installed releases were read in (they come before the pins)."""
    return f"in {where['where']}: " if any(not _pinned_by(hit) for hit in hits) else ""


def check_installed_advisories(root: Path, env=None, *, posture=None) -> Check:
    """H500 — is a release on the known-compromised list installed in the hub's interpreter?
    That is ``<root>/.venv``, read as files when another interpreter runs the doctor
    (``_hub_packages``). Advisory: a warning names each release, where it was found, its steps
    and the ``--ack`` that stops the hub's start-up warning; an acknowledged release stays a
    warning while it is installed. A release that this profile's MCP servers or extensions pin
    is named with them. A check that could not tell, the hub's packages it could
    not read included, is skipped with its reason, never shown as ok."""
    try:
        if posture is None:
            from agents.core.security.dep_audit import advisory_posture as posture
        where = _hub_packages(root)
        report = posture(data_root=resolve_data_root(root, env), **_hub_search(where))
    except Exception as exc:  # noqa: BLE001  (a broken install must still get its report)
        return Check("no_compromised_pkg", SKIP, "advisories_unavailable", type(exc).__name__)
    hits = report.get("hits") or []
    waiting = [hit for hit in hits if not hit.get("acknowledged")]
    if waiting:
        steps = [step for hit in waiting for step in hit.get("remediation", [])]
        steps += [f"then: {hit['ack']} (the hub stops warning at start)" for hit in waiting]
        return Check("no_compromised_pkg", WARN, "compromised_version_installed",
                     _read_in(waiting, where)
                     + "; ".join(f"{hit['package']}=={hit['version']}{_pinned_by(hit)} ({hit['id']}, {hit['severity']}): "
                                 f"remove it and rotate this machine's credentials, see {hit['url']}; "
                                 f"then {hit['ack']}" for hit in waiting),
                     {"hits": hits, "steps": steps, "read": where["where"]})
    if hits:
        return Check("no_compromised_pkg", WARN, "acknowledged_still_installed",
                     _read_in(hits, where)
                     + "; ".join(f"{hit['package']}=={hit['version']}{_pinned_by(hit)} ({hit['id']}) is still "
                                 + ("there" if _pinned_by(hit) else "installed")
                                 for hit in hits), {"hits": hits, "read": where["where"]})
    if report.get("status") != "ok":
        return Check("no_compromised_pkg", SKIP, "inventory_incomplete",
                     f"{len(report.get('errors') or [])} distribution(s) of a listed package or list(s) of "
                     "pinned packages unreadable")
    checked = f"{len(report.get('checked') or [])} advisories checked"
    if where["scope"] == "not_hub_interpreter":
        return Check("no_compromised_pkg", SKIP, "not_hub_interpreter",
                     f"{where['gap']}: only {where['where']} was read ({checked}, no hit), "
                     "and that says nothing about the hub's packages")
    if where["gap"]:
        return Check("no_compromised_pkg", SKIP, "hub_packages_partly_read",
                     f"{checked} in {where['where']}, no hit, but {where['gap']}: run "
                     f"{bootstrap.venv_python(root)} scripts/doctor.py to read them all")
    return Check("no_compromised_pkg", OK, "no_compromised_release", f"{checked} in {where['where']}")


#: ``--ack`` outcome → exit status: 0 recorded, 2 not a known advisory id, else 1.
ACK_EXIT = {"acknowledged": 0, "unknown_advisory": 2}


def ack_advisory(root: Path, advisory_id: str, env=None, *, acknowledge=None) -> dict:
    """``--ack <id>``: record that the owner dealt with a known-compromised release still
    installed in the hub's interpreter (read as the ``no_compromised_pkg`` row reads it), so
    the hub stops warning about it at start (H500). Writes one file under the data root;
    refuses an unknown id, an incident with nothing installed and an acknowledgement file it
    cannot read."""
    where = {"where": ""}
    try:
        if acknowledge is None:
            from agents.core.security.dep_audit import acknowledge
        where = _hub_packages(root)
        outcome = acknowledge(advisory_id, data_root=resolve_data_root(root, env), **_hub_search(where))
    except Exception as exc:  # noqa: BLE001
        outcome = {"status": "ack_not_saved", "detail": type(exc).__name__}
    return {**outcome, "read": where["where"], "ok": outcome.get("status") == "acknowledged"}


def check_runtimes(opener=urllib.request.urlopen) -> Check:
    rows = bootstrap.detect_runtimes(opener=opener)
    reachable = [r["name"] for r in rows if r["reachable"]]
    detail = ";".join(f"{r['name']}={r['reason']}" for r in rows)
    if reachable:
        return _result("runtimes", True, "found:" + ",".join(reachable), detail)
    return _result("runtimes", False, "no_local_runtime", detail)


#: Where ``nerva -p NAME doctor`` puts the address of that profile's running hub. The hyphens keep
#: it from being an environment variable, so no shell or .env file sets it and no table lists it.
#: Empty means that no hub of the profile answered: then no hub is asked at all, because the
#: default address can be another profile's.
PROFILE_HUB = "profile-hub-url"


def hub_url(env=None) -> str:
    """The hub the doctor probes — the address ``nerva status`` reads, derived the same
    way (``agents.cli.client.hub_url``: ``NERVA_HUB_URL``, else ``JARVIS_HOST`` /
    ``JARVIS_PORT``). Mirrored so the doctor stays stdlib-only and import-light;
    ``tests/test_doctor.py`` pins the two equal. /readyz and the route read share it, so
    the readyz verdict vouches for the hub the credential goes to."""
    env = os.environ if env is None else env
    explicit = (env.get("NERVA_HUB_URL") or env.get(PROFILE_HUB) or "").strip()
    if explicit:
        return explicit.rstrip("/")
    host = (env.get("JARVIS_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port = (env.get("JARVIS_PORT") or "8080").strip() or "8080"
    if host in WILDCARD_HOSTS:
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"  # an IPv6 literal (::1): unbracketed, the URL has no host
    return f"http://{host}:{port}"


def _pilot_json(path: str, *, env, opener, admin=False, rpc=False) -> tuple[dict, str]:
    """Read fixed pilot metadata with the doctor's existing HTTP/credential boundary."""
    url = hub_url(env) + path
    auth_env = {"JARVIS_ADMIN_TOKEN": env.get("JARVIS_ADMIN_TOKEN", "")} if admin else env
    headers = _hub_headers(auth_env, url)
    data = None
    if rpc:
        headers["Content-Type"] = "application/json"
        data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode()
    try:
        request = urllib.request.Request(url, headers=headers, data=data,
                                         method="POST" if rpc else "GET")
        response = opener(request, timeout=5.0)
        try:
            status = int(getattr(response, "status", 200))
            raw = response.read(1_048_577)
        finally:
            response.close()
        if status != 200:
            return {}, f"http_status:{status}"
        if len(raw) > 1_048_576:
            return {}, "reply_too_large"
        payload = json.loads(raw)
    except urllib.error.HTTPError as exc:
        exc.close()
        return {}, f"http_status:{exc.code}"
    except (ValueError, TypeError, http.client.InvalidURL):
        return {}, "malformed_reply"
    except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException):
        return {}, "hub_unreachable"
    return (payload, "") if isinstance(payload, dict) else ({}, "malformed_reply")


def _pilot_model(payload: dict, error: str) -> Check:
    provider, model = payload.get("backend"), _text(payload.get("configured_model"))
    # Emit bounded model identity, not endpoint/settings payloads or raw errors.
    if model and (len(model) > 200 or any(ord(char) < 32 or ord(char) == 127 for char in model)):
        model = None
    rows = payload.get("models")
    matches = [row for row in (rows if isinstance(rows, list) else [])
               if isinstance(row, dict) and row.get("provider") == provider
               and row.get("id") == model and row.get("configured") is True]
    ok = (not error and provider in ("ollama", "lm-studio") and model is not None
          and len(matches) == 1 and matches[0].get("available") is True
          and matches[0].get("resident") is True)
    detail = f"{provider}/{model}" if provider in ("ollama", "lm-studio") and model else ""
    if not ok:
        detail += "; check the selected, already-installed model in Admin > local models"
    return Check("local_model", OK if ok else FAIL,
                 "configured_model_resident" if ok else error or "configured_model_not_verified",
                 detail.lstrip("; "))


def _pilot_fallback(payload: dict, error: str) -> Check:
    rows = payload.get("llm")
    values = [row.get("value") for row in (rows if isinstance(rows, list) else [])
              if isinstance(row, dict) and row.get("key") == "cloud_fallback"]
    ok = not error and values == ["never"]
    return Check("fallback_policy", OK if ok else FAIL,
                 "configured_fallback_never" if ok else error or "fallback_not_verified_never",
                 "Verify stored cloud fallback is 'never' in Admin > LLM settings. "
                 "Auto-policy fallback only; explicit cloud agents are unaffected. "
                 "Confirm a strict-local agent for the pilot; settings can take 30s to apply.")


def _pilot_memory(payload: dict, error: str) -> Check:
    reason = error
    if not reason and (payload.get("jsonrpc") != "2.0" or type(payload.get("id")) is not int
                       or payload["id"] != 1 or "error" in payload):
        reason = "mcp_catalog_unavailable"
    result = payload.get("result")
    tools = result.get("tools") if isinstance(result, dict) else None
    matches = [tool for tool in (tools if isinstance(tools, list) else [])
               if isinstance(tool, dict) and tool.get("name") == "route_memory_search"]
    if not reason and len(matches) != 1:
        reason = "memory_tool_missing_or_ambiguous"
    if not reason:
        annotations = matches[0].get("annotations")
        if not isinstance(annotations, dict) or annotations.get("readOnlyHint") is not True:
            reason = "memory_read_hint_missing"
        schema = matches[0].get("inputSchema")
        schema = schema if isinstance(schema, dict) else {}
        props = schema.get("properties")
        query = props.get("q") if isinstance(props, dict) else None
        required = schema.get("required", [])
        if not reason and (schema.get("type") != "object" or not isinstance(query, dict)
                           or query.get("type") != "string" or not isinstance(required, list)
                           or any(key != "q" for key in required)):
            reason = "memory_query_schema_incompatible"
    return Check("mcp_memory", FAIL if reason else OK, reason or "memory_read_catalog_verified",
                 "Catalog metadata only; memory read: not tested. "
                 "If blocked, check existing MCP enablement/authentication and the read-route catalog.")


def run_local_pilot(root: Path = REPO_ROOT, *, env=None, opener=None) -> DoctorReport:
    """Reuse existing hub reads; never start services, bootstrap settings, or execute tools."""
    env = os.environ if env is None else env
    opener = opener or hub_open
    url = hub_url(env)
    try:
        parts = urllib.parse.urlsplit(url)
        local = (parts.scheme in ("http", "https") and is_loopback_url(url)
                 and parts.username is None and parts.password is None
                 and not parts.query and not parts.fragment)
    except ValueError:
        local = False
    if not local:
        return DoctorReport(False, str(root), [Check(
            "hub", FAIL, "local_hub_required",
            "Run this command on the hub computer with a loopback HTTP(S) address; no request sent.")])
    ready = check_readyz(opener, env=env)
    checks = [Check("hub", OK if ready.status == OK else FAIL, ready.reason,
                    "Existing local hub; no service was started.")]
    if ready.status != OK:
        checks.extend(Check(name, SKIP, "hub_not_ready", "Re-run when the intended hub is ready.")
                      for name in ("local_model", "fallback_policy", "mcp_memory"))
        return DoctorReport(False, str(root), checks)
    checks.append(_pilot_model(*_pilot_json("/api/models/local", env=env, opener=opener, admin=True)))
    checks.append(_pilot_fallback(*_pilot_json("/api/admin/settings/llm", env=env, opener=opener, admin=True)))
    checks.append(_pilot_memory(*_pilot_json("/api/mcp/server/rpc", env=env, opener=opener, rpc=True)))
    return DoctorReport(all(check.status == OK for check in checks), str(root), checks)


def format_local_pilot(report: DoctorReport) -> str:
    lines = ["Nerva local pilot — read-only prerequisite check"]
    for check in report.checks:
        lines.append(f"[{check.status}] {check.name}: {check.reason} — {check.detail}")
    lines.append("Prerequisites: " + ("verified" if report.ok else "NOT verified; resolve the failed checks"))
    lines.append("inference: not tested; memory read: not tested; agent routing: not tested.")
    lines.append("The hub may record authentication audit events and refresh metadata caches.")
    lines.append("Next: run one authorized synthetic request on a strict-local agent and verify its provider trace.")
    return "\n".join(lines)


def check_readyz(opener=None, url: str | None = None, timeout: float = 2.0,
                 *, env=None) -> Check:
    given = os.environ if env is None else env
    if not url and given.get(PROFILE_HUB) == "" and not (given.get("NERVA_HUB_URL") or "").strip():
        return _result("readyz", False, "server_not_running", "no hub that runs the selected profile answers; "
                       "start it with `nerva profile start NAME --port PORT`")
    url = url or hub_url(env) + READYZ_PATH
    opener = opener or hub_open
    try:
        resp = opener(url, timeout=timeout)
        status = int(getattr(resp, "status", None) or getattr(resp, "code", 200))
        try:
            body = resp.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        close = getattr(resp, "close", None)
        if close:
            close()
    except urllib.error.HTTPError as exc:
        return _result("readyz", False, f"readyz_status:{exc.code}", "server up but not ready")
    except (ValueError, http.client.InvalidURL):
        return _result("readyz", False, "hub_url_invalid", f"{url} — check NERVA_HUB_URL")
    except (urllib.error.URLError, TimeoutError, OSError):
        return _result("readyz", False, "server_not_running", url)
    except http.client.HTTPException as exc:  # something answers, but not in HTTP
        return _result("readyz", False, "readyz_bad_reply", f"{url}: {type(exc).__name__}")
    if status != 200:
        return _result("readyz", False, f"readyz_status:{status}")
    return _result("readyz", True, "ready", body[:200])


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect is refused: returning None leaves the 3xx to urllib's default error
    handler, which raises HTTPError. A credential never follows one to another address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _dialled_host(url: str) -> str:
    """The host urllib dials for *url*. A bare IPv6 netloc (``http://::1:8080``) has no
    ``hostname`` for ``urlsplit``, yet http.client dials it, splitting the port at the
    last colon after any ``]``; the same split is made here. It is made first for any
    unbracketed netloc with two colons or more: ``urlsplit`` reads
    ``0:0:0:0:0:0:0:1:8080`` as host ``0``, which is not what is dialled (review-H273f n1)."""
    parts = urllib.parse.urlsplit(url)
    netloc = parts.netloc.rpartition("@")[2]
    if "[" not in netloc and netloc.count(":") > 1:
        return netloc[:netloc.rfind(":")]
    if parts.hostname:
        return parts.hostname
    colon, bracket = netloc.rfind(":"), netloc.rfind("]")
    return netloc[:colon] if colon > bracket else netloc


def is_loopback_url(url: str) -> bool:
    """Whether *url* names this machine, decided by address rather than by spelling: the
    name ``localhost`` (a trailing dot too) or any loopback address, however it is written
    (``127.0.0.2``, ``127.1``, ``2130706433``, ``::1``, ``::ffff:127.0.0.1``). Each of those
    reaches this machine's listener; a list of spellings let the others through a proxy. A
    URL with no host (``file:``, ``data:``) names no machine."""
    try:
        host = _dialled_host(url)
    except ValueError:
        return False
    host = host.strip("[]").rstrip(".").lower()
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            address = ipaddress.IPv4Address(socket.inet_aton(host))   # 127.1, 2130706433 …
        except OSError:
            return False
    # An IPv4-mapped loopback (::ffff:127.0.0.1): the patched ipaddress counts it as
    # loopback, the 3.12 releases before that fix do not.
    mapped = getattr(address, "ipv4_mapped", None)
    return bool(address.is_loopback or (mapped is not None and mapped.is_loopback))


def hub_open(request, timeout: float = 10.0):
    """Open a request to the hub over http or https: never follows a redirect, and never
    goes through a proxy to a hub on this machine or in the home network (an ``http_proxy``
    with no ``no_proxy`` entry would otherwise answer ``/readyz`` itself and receive the credential
    in clear text). Any other scheme (``file:``, ``data:``) is a ``ValueError``, which the checks
    name ``hub_url_invalid``; there is always a timeout."""
    url = str(getattr(request, "full_url", request))
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"the hub address is not http or https ({scheme or 'no scheme'})")
    handlers = [_RefuseRedirects()]
    home = is_loopback_url(url)
    if not home:
        try:
            from agents.core.outbound import at_home

            home = at_home(urllib.parse.urlsplit(url).hostname or "")
        except Exception:  # noqa: BLE001  (a broken install must still get its report)
            home = False
    if home:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)


def _hub_token(env, name: str) -> str:
    """The hub token *name* in *env*; one named as ``{{secret:NAME}}`` (H272) is read from the
    hub's own store, as the hub reads it, and its text is never sent."""
    value = env.get(name) or ""
    if "{{" in value:
        from agents.core.env_config import in_use

        value = in_use(name, value) or ""
    return value.strip()


def _hub_headers(env, url: str = "") -> dict:
    """The least-privileged local credential that opens the (user-guarded) route read at
    *url*: ``JARVIS_USER_TOKEN`` when set, else ``JARVIS_ADMIN_TOKEN``, and that one only
    to a hub on this machine (``is_loopback_url``) — never both, so the admin token stays
    home whenever a user token will do, and never leaves this machine. Never printed."""
    headers = {"Accept": "application/json"}
    user = _hub_token(env, "JARVIS_USER_TOKEN")
    admin = _hub_token(env, "JARVIS_ADMIN_TOKEN")
    if user:
        headers["x-user-token"] = user
    elif admin and is_loopback_url(url):
        headers["x-admin-token"] = admin
    return headers


def _text(value) -> str | None:
    """A non-empty string from the hub's reply, else None (a strict check reads no
    ``0``/``False``/``""`` as a name)."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


RUNTIME_PATH = "/api/status/runtime"
_STARTED_BY = {"desktop": "started by the desktop app", "service": "started by a service manager",
               "container": "started by a container", "terminal": "started in a terminal"}
#: The report's text fields, each in its own shape: anything else from the wire reads unknown.
_RUNTIME_TEXT = {"startup_revision": r"[0-9a-f]{12}", "checkout_revision": r"[0-9a-f]{12}",
                 "hud_entry": r"index-[A-Za-z0-9_-]{1,64}\.js", "profile": r"[a-z0-9][a-z0-9_-]{0,31}",
                 "service_manager": r"systemd|launchd|s6|nssm", "started_by": "|".join(_STARTED_BY)}


def _runtime_facts(payload: dict) -> dict:
    facts = {}
    for key, shape in _RUNTIME_TEXT.items():
        value = payload.get(key)
        facts[key] = value if isinstance(value, str) and re.fullmatch(shape, value, re.ASCII) else None
    for key, most in (("port", 65535), ("pid", 2 ** 32)):
        value = payload.get(key)
        facts[key] = value if type(value) is int and 0 < value <= most else None
    return facts


def _own_build(root: Path, env) -> dict:
    """This checkout's revision and interface build, and the profile and data folder this shell
    selects. A fact that cannot be read is None, and is not compared."""
    own: dict = {"revision": None, "hud_entry": None, "profile": None, "hub_pid": None, "data_root": None}
    try:
        from agents.core import paths, support_bundle
        from agents.core.install_identity import HUB_LOCK_FILE

        own["revision"] = support_bundle.checkout_revision(root)
        own["hud_entry"] = support_bundle.hud_entry(root / "agents" / "web" / "v2")
        own["profile"] = paths.profile_scope(env)[0]
        own["data_root"] = resolve_data_root(root, env)
        try:
            # Every hub writes its process id here when it takes the folder as its own.
            # An offline operation on the folder leaves the file empty: no hub has it.
            own["hub_pid"] = int((own["data_root"] / HUB_LOCK_FILE).read_text(encoding="ascii").strip() or 0)
        except FileNotFoundError:
            own["hub_pid"] = 0
    except Exception:  # noqa: BLE001  (a broken install, a refused profile: other rows name it)
        return own
    return own


def check_running_hub(root: Path, opener=None, *, readyz: Check | None = None, env=None) -> Check:
    """D13 — which hub answers at the address the doctor (and the owner's browser) uses, and is
    it this checkout's? Shows its revision, port, profile, process id and who started it, and
    warns, with what to do, before someone tests a build that is not the one on disk here."""
    name = "running_hub"
    if readyz is not None and readyz.status != OK:
        return Check(name, SKIP, "skipped:hub_down" if readyz.reason == "server_not_running" else "skipped:hub_not_ready",
                     "the running hub says which build and process it is; start it, then re-run")
    env = os.environ if env is None else env
    address = hub_url(env)
    payload, error = _pilot_json(RUNTIME_PATH, env=env, opener=opener or hub_open)
    if error in ("http_status:401", "http_status:403"):
        return _result(name, False, "needs_token", "set JARVIS_USER_TOKEN (JARVIS_ADMIN_TOKEN is sent only to a "
                                                   "hub on this machine) to read which build answers")
    if error == "http_status:404":
        return _result(name, False, "wrong_build:older_hub",
                       f"the hub at {address} is too old to say which build it is: stop it and start this checkout's")
    if error:
        return _result(name, False, error, f"{address} did not say which build it is")
    hub, own = _runtime_facts(payload), _own_build(Path(root), env)
    manager = f" ({hub['service_manager']})" if hub["service_manager"] else ""
    detail = (f"revision {hub['startup_revision'] or 'unknown'}, port {hub['port'] or 'unknown'}, "
              f"profile {hub['profile'] or 'unknown'}, process {hub['pid'] or 'unknown'}, "
              f"{_STARTED_BY.get(hub['started_by'], 'started by: unknown')}{manager}")
    wrong, steps = _build_differences(hub, own, address)
    if wrong:
        return Check(name, WARN, "wrong_build:" + ",".join(wrong), detail, {"steps": steps})
    if not (own["revision"] and hub["startup_revision"]):
        return Check(name, SKIP, "revision_unknown", detail + "; without Git metadata the builds cannot be compared")
    return _result(name, True, "this_checkout", detail)


def _build_differences(hub: dict, own: dict, address: str) -> tuple[list, list]:
    wrong, steps = [], []
    if own["revision"] and hub["checkout_revision"] not in (None, own["revision"]):
        wrong.append("other_checkout")
        steps.append(f"the hub at {address} runs from another checkout, at {hub['checkout_revision']}; this one is at "
                     f"{own['revision']}: open this checkout's hub instead (NERVA_HUB_URL or JARVIS_PORT names its address)")
    elif own["revision"] and hub["startup_revision"] not in (None, own["revision"]):
        wrong.append("old_revision")
        steps.append(f"the hub started at {hub['startup_revision']} and this checkout is now at {own['revision']}: "
                     "restart the hub to test this build")
    elif own["hud_entry"] and hub["hud_entry"] not in (None, own["hud_entry"]):
        wrong.append("other_interface")
        steps.append(f"the hub serves the interface build {hub['hud_entry']}; this checkout has {own['hud_entry']}: "
                     "it runs from another folder, open this checkout's hub instead")
    if own["profile"] and hub["profile"] not in (None, own["profile"]):
        wrong.append("other_profile")
        steps.append(f"the hub uses the profile {hub['profile']}; this shell selects {own['profile']}: "
                     f"re-run with `nerva -p {hub['profile']}`, or open the other profile's hub")
    elif own["hub_pid"] is not None and hub["pid"] and is_loopback_url(address) and own["hub_pid"] != hub["pid"]:
        wrong.append("other_data")
        steps.append(f"the hub keeps its data in another folder than this shell selects ({own['data_root']}): "
                     "set JARVIS_HOME as that hub has it, or open the hub of this folder")
    return wrong, steps


def check_host_resources(root: Path, env=None, *, sample=None) -> Check:
    """D14 — memory and disk, by the hub's own readings and limits (H161), but taken by this
    process: a full disk or memory is a reason the hub is down, and then only this row says so."""
    name = "host_resources"
    try:
        from agents.core import resource_pressure as rp

        data = resolve_data_root(Path(root), env)
        data = next((folder for folder in (data, *data.parents) if folder.exists()), data)
        taken = (sample or rp.host_sample)([os.path.abspath(os.sep), str(data)])
        limits = rp.DEFAULT_THRESHOLDS
    except Exception as exc:  # noqa: BLE001  (a broken install must still get the rest of the report)
        return Check(name, SKIP, "resources_unreadable", type(exc).__name__)
    readings = ([] if taken.memory is None else [f"memory {taken.memory:.0f}% used"])
    readings += [f"{path} {used:.0f}% full" for path, used in taken.disks.items()]
    low, steps = [], []
    if taken.memory is not None and taken.memory >= limits["ram_warn"]:
        low.append("memory")
        steps.append("close programs you do not need, or choose a smaller local model")
    full = [path for path, used in taken.disks.items() if used >= limits["disk_warn"]]
    if full:
        low.append("disk")
        steps.append(f"free space on {', '.join(full)}, or point JARVIS_HOME at another drive")
    detail = ", ".join(readings)
    if low:
        return Check(name, WARN, "low:" + ",".join(low), detail, {"steps": steps})
    if taken.memory is None or not taken.disks:
        return Check(name, SKIP, "resources_unreadable", detail or "neither memory nor disk could be read")
    return _result(name, True, "enough", detail)


def check_runtime_resolves(opener=None, *, readyz: Check | None = None,
                           env=None, url: str | None = None,
                           timeout: float = 10.0) -> Check:
    """Does the route a Jarvis turn takes resolve to a usable model — not "does some
    runtime answer"? Ok only when the hub's verdict is ``ready: true`` AND names the
    route, provider and model it resolved; every other verdict warns with the hub's
    named reason and a detail naming route/provider/model.

    Runs only after ``readyz`` is ok: the verdict belongs to the running hub, so with no
    ready hub the check did not run and says so (``skip``), rather than passing. Any
    failure to read the verdict — a refused token, a reply cut off mid-body, a listener
    that does not speak HTTP — is a named reason too, never a traceback.
    """
    name = "runtime_resolves"
    if readyz is not None and readyz.status != OK:
        cause = {"server_not_running": "hub_down",
                 "hub_url_invalid": "hub_url_invalid"}.get(readyz.reason, "hub_not_ready")
        return Check(name, SKIP, f"skipped:{cause}",
                     "the route is resolved by the running hub — start it, then re-run")
    env = os.environ if env is None else env
    url = url or hub_url(env) + COMMAND_CENTER_PATH
    opener = opener or hub_open
    headers = _hub_headers(env, url)
    try:
        request = urllib.request.Request(url, headers=headers, method="GET")
        resp = opener(request, timeout=timeout)
        try:
            raw = resp.read()
        finally:
            close = getattr(resp, "close", None)
            if close:
                close()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            sent = next((h for h in ("x-user-token", "x-admin-token") if h in headers), None)
            if sent is not None:
                hint = (f"the hub refused the {sent} sent — check JARVIS_USER_TOKEN / "
                        "JARVIS_ADMIN_TOKEN")
            elif (env.get("JARVIS_ADMIN_TOKEN") or "").strip():
                hint = ("the admin token is sent only to a hub on this machine: set "
                        "JARVIS_USER_TOKEN to read the route of this one")
            else:
                hint = "set JARVIS_USER_TOKEN (or JARVIS_ADMIN_TOKEN) to read the route"
            return _result(name, False, "needs_token", hint)
        return _result(name, False, f"command_center_status:{exc.code}")
    except (ValueError, http.client.InvalidURL):
        return _result(name, False, "hub_url_invalid", f"{url} — check NERVA_HUB_URL")
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        # IncompleteRead (a hub killed mid-reply) and BadStatusLine (a listener that does
        # not speak HTTP) are HTTPException, not OSError — named here, not a traceback.
        return _result(name, False, "hub_unreachable", f"{url}: {type(exc).__name__}")
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        payload = None
    model = payload.get("model") if isinstance(payload, dict) else None
    if not isinstance(model, dict):
        return _result(name, False, "malformed_reply", "no model block in the hub's reply")

    ready = model.get("ready")
    route = _text(model.get("route"))
    provider = _text(model.get("selected_provider")) or _text(model.get("active_provider"))
    model_id = _text(model.get("selected_model")) or _text(model.get("active_model"))
    reason = _text(model.get("reason")) or "unreported"
    detail = f"route={route or 'none'} provider={provider or 'none'} model={model_id or 'none'}"
    if ready is True:
        if not (route and provider and model_id):
            # A strict check never turns green on a verdict that does not say what resolves.
            return _result(name, False, "malformed_reply", f"ready without a named route: {detail}")
        return _result(name, True, f"resolves:{provider}/{model_id}", f"{detail} ({reason})")
    rows = model.get("resident_models")
    residents = [
        f"{row.get('provider')}/{row.get('id')}"
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict) and _text(row.get("provider")) and _text(row.get("id"))
    ]
    if residents:
        detail += " resident=" + ",".join(residents[:8])
    return _result(name, False, reason, detail)


def _shown(value) -> str:
    """One printable line of the hub's text: no control character reaches the terminal."""
    text = value if isinstance(value, str) else ""
    return "".join(ch if ch.isprintable() else " " for ch in text)[:500]


def _provider_rows(raw) -> list:
    """The hub's provider rows, or ``[]`` when the reply is not one: every row must name its
    provider and a state this doctor knows, since an unread row must not look like a pass."""
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return []
    rows = payload.get("providers") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not all(
            isinstance(r, dict) and _text(r.get("provider")) and r.get("state") in PROVIDER_STATES for r in rows):
        return []
    return rows


def check_provider_keys(opener=None, *, readyz: Check | None = None, env=None,
                        enabled: bool = False, timeout: float = 60.0) -> Check:
    """H008 — does each configured provider accept its key? Only with ``--providers``, and only
    by the running hub, which holds the keys and the guarded client: this process reads no key
    and reaches no provider. The admin credential goes to a hub on this machine or nowhere."""
    name = "provider_keys"
    if not enabled:
        return Check(name, SKIP, "not_requested",
                     "`nerva doctor --providers` asks each configured provider whether its key works")
    env = os.environ if env is None else env
    offline = "`nerva config env --credentials` lists which keys are set without the hub"
    if readyz is not None and readyz.status != OK:
        cause = {"server_not_running": "hub_down",
                 "hub_url_invalid": "hub_url_invalid"}.get(readyz.reason, "hub_not_ready")
        return Check(name, FAIL, cause, f"nothing was asked: the running hub does this. Start it, then re-run; {offline}")
    url = hub_url(env) + PROVIDER_PROBE_PATH
    if not is_loopback_url(url):
        return Check(name, FAIL, "local_hub_required",
                     "nothing was asked: run this on the hub's own computer, the admin token stays there")
    headers = {**_hub_headers({"JARVIS_ADMIN_TOKEN": env.get("JARVIS_ADMIN_TOKEN", "")}, url),
               "Content-Type": "application/json"}
    body = json.dumps({"report": True, "force": True}).encode()
    try:
        response = (opener or hub_open)(
            urllib.request.Request(url, data=body, headers=headers, method="POST"), timeout=timeout)
        try:
            raw = response.read(1_048_577)      # a longer reply is cut, so it does not parse
        finally:
            response.close()
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in (401, 403):
            return Check(name, FAIL, "needs_admin_token",
                         "set JARVIS_ADMIN_TOKEN in this shell to the hub's admin token, then re-run")
        return Check(name, FAIL, f"provider_check_status:{exc.code}",
                     "the running hub may be older than this command: restart it, then re-run")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, http.client.HTTPException) as exc:
        return Check(name, FAIL, "hub_unreachable", f"{url}: {type(exc).__name__}")
    rows = _provider_rows(raw)
    if not rows:
        return Check(name, FAIL, "malformed_reply", "the hub's reply is not a provider report")
    return _provider_verdict(rows)


def _provider_verdict(rows: list) -> Check:
    name = "provider_keys"
    count = {state: sum(r["state"] == state for r in rows) for state in PROVIDER_STATES}
    summary = (f"{count['working']} working, {count['failed']} failing, {count['unverified']} not verified, "
               f"{count['not_checkable']} not checkable, {count['not_configured']} without a key")
    data = {"providers": rows}
    if count["failed"]:
        return Check(name, FAIL, f"failing:{count['failed']}", summary, data)
    if count["unverified"]:
        return Check(name, WARN, f"unverified:{count['unverified']}", summary, data)
    if count["not_checkable"]:
        return Check(name, WARN, f"not_checkable:{count['not_checkable']}", summary, data)
    if count["working"]:
        return Check(name, OK, f"working:{count['working']}", summary, data)
    return Check(name, SKIP, "none_configured", "no cloud provider has a key: nothing to ask", data)


def _provider_lines(rows: list) -> list:
    """The printed rows: every provider with a key; the rest are only counted above. A row whose
    key another row judged is printed (``same``) and not counted."""
    lines = []
    for row in rows:
        if row["state"] in ("not_configured", "no_key_needed"):
            continue
        mark = {"working": "ok  ", "failed": "FAIL", "unverified": "warn", "not_checkable": "skip",
                "same_key": "same"}[row["state"]]
        key = _shown(row.get("key_name"))
        total = row.get("key_count")
        if key and type(total) is int and total > 1 and type(row.get("key_index")) is int:
            key += f", key {row['key_index']} of {total}"
        models = row.get("models")
        lines.append(f"         [{mark}] {_shown(row.get('display_name')) or _shown(row['provider'])}"
                     + (f" ({key})" if key else "") + f": {_shown(row.get('message'))}"
                     + (f"; it lists {models} model(s)" if row["state"] == "working" and type(models) is int else ""))
        if _text(row.get("action")):
            lines.append(f"                do: {_shown(row['action'])}")
    return lines


def check_voice(opener=None, *, readyz: Check | None = None, env=None, url: str | None = None,
                timeout: float = 10.0) -> Check:
    """H613 — which voice engines the running hub has, in one row: ``tts edge, piper(binary,
    3 voices), command(ready); stt faster-whisper``. An absent optional engine is
    information, not a problem; the row warns when a TTS/STT command provider is
    configured but will not run (``changed_since_approval``, ``not_armed``, ``exe_missing``,
    ``safe_mode``) and when faster-whisper is installed but its model did not load, naming why.
    An installed Kokoro that cannot speak is named with what it misses. Skipped while the hub is down, like ``runtime_resolves``."""
    name = "voice"
    if readyz is not None and readyz.status != OK:
        return Check(name, SKIP, "skipped:hub_not_ready", "read from the running hub — start it, then re-run")
    env = os.environ if env is None else env
    url = url or hub_url(env) + VOICE_CAPABILITIES_PATH
    opener = opener or hub_open
    try:
        resp = opener(urllib.request.Request(url, headers=_hub_headers(env, url), method="GET"), timeout=timeout)
        try:
            payload = json.loads(resp.read())
        finally:
            close = getattr(resp, "close", None)
            if close:
                close()
    except urllib.error.HTTPError as exc:
        return _result(name, False, f"capabilities_status:{exc.code}")
    except (ValueError, TypeError):
        return _result(name, False, "malformed_reply", "the hub's voice capabilities are not JSON")
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        return _result(name, False, "hub_unreachable", f"{url}: {type(exc).__name__}")
    providers = payload.get("providers") if isinstance(payload, dict) else None
    if not isinstance(providers, dict):
        return _result(name, False, "malformed_reply", "no providers block in the hub's reply")
    tts = [label for label, key in (("edge", "edge_tts"), ("kokoro", "kokoro"), ("xtts", "xtts"),
                                    ("elevenlabs", "elevenlabs"), ("fish", "fish_audio")) if providers.get(key)]
    piper = providers.get("piper") if isinstance(providers.get("piper"), dict) else {}
    if piper.get("via"):
        voices = piper.get("voices") if isinstance(piper.get("voices"), list) else []
        tts.append(f"piper({piper['via']}, {len(voices)} voice{'s' if len(voices) != 1 else ''})")
    commands = providers.get("command") if isinstance(providers.get("command"), dict) else {}
    broken = []
    for side in ("tts", "stt"):
        state = commands.get(side) if isinstance(commands.get(side), dict) else {}
        if not state.get("configured"):
            continue
        if state.get("ready"):
            (tts if side == "tts" else []).append("command(ready)")
        else:
            broken.append(f"{side} command: {_text(state.get('reason')) or 'not ready'}")
    kokoro = providers.get("kokoro_status") if isinstance(providers.get("kokoro_status"), dict) else {}
    unusable = kokoro.get("available") is False and _text(kokoro.get("reason")) not in (None, "not_installed")
    stt = _text(providers.get("stt")) or "none"
    stt_error = _text(payload.get("stt_error"))
    detail = f"tts {', '.join(tts) or 'none (the browser speaks)'}; stt {stt}"
    if unusable:
        detail += f"; kokoro not usable: {_text(kokoro.get('message')) or _text(kokoro.get('reason'))}"
    if broken:
        broken += [stt_error] if stt_error else []
        return _result(name, False, "voice_command_not_ready", f"{detail} — {'; '.join(broken)}")
    if stt_error:
        return _result(name, False, "whisper_not_loaded", f"{detail} — {stt_error}")
    return _result(name, True, "voice_ok", detail)


# Configuration keys worth naming: every key a .env file sets, and the process
# environment's keys the hub's own code reads (found by reading agents/ and serve.py)
# or that carry Nerva's prefixes. The rest of a shell's environment (PATH, HOME, other
# tools' tokens …) is not Nerva configuration.
CONFIG_PREFIXES = ("JARVIS_", "NERVA_")
OS_NAMES = frozenset({
    "PATH", "HOME", "USER", "USERNAME", "USERPROFILE", "LOGNAME", "SHELL", "PWD", "OLDPWD", "LANG",
    "LANGUAGE", "TERM", "TZ", "TMP", "TEMP", "TMPDIR", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
    "SYSTEMROOT", "COMSPEC", "PATHEXT", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR",
    "XDG_SESSION_TYPE", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
    "DBUS_SESSION_BUS_ADDRESS", "GITHUB_STEP_SUMMARY",
})
# A read of the environment in the hub's code: through os.environ or a helper, through
# a mapping bound to it (``env.get(...)``, as GroupPolicy.from_env reads its group
# allowlist), a module constant naming a variable (``*_ENV = "..."``, private ones too, as
# proxy_trust names uvicorn's forwarding knobs and http_client its CA bundle), a pool's
# ``from_env("NAME", "NAMES")`` or a descriptor's ``*_env="NAME"`` keyword (the providers'
# keys and base URLs).
_ENV_READ = re.compile(
    r"""(?:os\.environ\.get|os\.getenv|environ\.get|\benv\.get|env_str|env_int|env_flag|env_float|env_list"""
    r"""|env_json_object|env_int_map)\(\s*["']([A-Z][A-Z0-9_]+)["']"""
    r"""|environ\[\s*["']([A-Z][A-Z0-9_]+)["']\s*\]"""
    r"""|^[ \t]*_?[A-Z][A-Z0-9_]*_ENV[ \t]*=[ \t]*["']([A-Z][A-Z0-9_]+)["']"""
    r"""|\bfrom_env\(\s*["']([A-Z][A-Z0-9_]+)["'](?:\s*,\s*["']([A-Z][A-Z0-9_]+)["'])?"""
    r"""|\b[a-z_]*_env\s*=\s*["']([A-Z][A-Z0-9_]+)["']""", re.M)
# A name from a .env file the doctor prints although nothing declares it: an identifier
# in one case, and only when python-dotenv gives it a real value. A mis-quoted
# multi-line value turns its lines into "keys": a PEM or base64 line is mixed case, and
# a base32 seed or a hex digest line is one case but its "value" is only "=" padding or
# nothing. Those are counted instead of printed.
_SHOWN_NAME = re.compile(r"(?:[A-Z_][A-Z0-9_]*|[a-z_][a-z0-9_]*)\Z")
# Every name the doctor prints is an identifier: a known prefix admits any suffix, and a
# suffix can carry terminal control characters (a title change, a screen clear).
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# A long run of hex digits, or of base32's alphabet, with a digit in it and no underscore
# is value material, not a name: a digest, a TOTP seed, an access key id.
_VALUE_SHAPED = re.compile(r"(?=[A-Za-z0-9]*[0-9])(?:[0-9a-f]{16,}|[A-Z2-7]{16,})\Z")
ENV_SOURCES_PATH = "/api/admin/env/sources"


def names_read_in(text: str) -> set:
    """The environment names one source file reads (see ``_ENV_READ``); a pool read names
    two (``from_env("GEMINI_API_KEY", "GEMINI_API_KEYS")``)."""
    return {group for m in _ENV_READ.finditer(text) for group in m.groups() if group}


def _code_base(root: Path) -> Path:
    return Path(root) if (Path(root) / "agents").is_dir() else REPO_ROOT   # the code this doctor ships with


def hub_env_names(root: Path) -> frozenset:
    """The environment names the hub's code reads (``agents/`` and ``serve.py``),
    found by reading the source, less the operating system's own variables."""
    names: set = set()
    base = _code_base(root)
    for path in [*sorted((base / "agents").rglob("*.py")), base / "serve.py"]:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        names.update(names_read_in(text))
    # A model provider's list of keys is read under the name of its one key and an S (key_pools).
    profiles = base / "agents" / "core" / "llm" / "providers" / "__init__.py"
    if profiles.is_file():
        keys = re.findall(r'auth_env="([A-Z][A-Z0-9_]+)"', profiles.read_text(encoding="utf-8", errors="replace"))
        names.update(f"{key}S" for key in keys)
    return frozenset(names - OS_NAMES)


def declared_env_names(root: Path) -> frozenset:
    """The names ``.env.example`` tells the owner to set (commented out or not). The
    example spells a hub variable ``NERVA_<X>`` (RB-2); the ``JARVIS_<X>`` the hub reads
    is the same declaration, so both spellings are in the answer."""
    try:
        text = (_code_base(root) / ".env.example").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return frozenset()
    declared = set(re.findall(r"^#?[ \t]*([A-Z][A-Z0-9_]+)=", text, re.M))
    try:
        from agents.core.env_config import other_spelling
    except Exception:  # noqa: BLE001  (a broken install: the names as written)
        return frozenset(declared)
    return frozenset(declared | {other_spelling(name) for name in declared if other_spelling(name)})


def _home_env(environ) -> Path | None:
    """The data-home .env the hub would read for this environment (``user_home``)."""
    raw = str(environ.get("JARVIS_USER_HOME", "") or "").strip()
    if not raw:
        return None
    try:
        return Path(raw).expanduser() / ".env"
    except (RuntimeError, KeyError):   # ~nosuchuser
        return Path(raw) / ".env"


def _not_utf8(path) -> bool:
    """A regular .env file python-dotenv cannot read (it decodes UTF-8): the hub's load
    raises on it."""
    try:
        if not os.path.isfile(path):
            return False
        Path(path).read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return True
    except (OSError, ValueError, TypeError):
        return False
    return False


def _file_state(ep, path) -> str:
    if path is None:
        return "not configured (no JARVIS_USER_HOME)"
    if ep.is_fifo(path):
        return f"{path} (a named pipe: the hub reads it, the doctor does not)"
    if _not_utf8(path):
        return f"{path} (present, not UTF-8: python-dotenv cannot read it, so the hub's load fails)"
    return f"{path} ({'present' if ep.is_file_or_fifo(path) else 'absent'})"


def _read_json(opener, url: str, headers: dict, timeout: float):
    request = urllib.request.Request(url, headers=headers, method="GET")
    resp = opener(request, timeout=timeout)
    try:
        return json.loads(resp.read().decode("utf-8", "replace"))
    finally:
        close = getattr(resp, "close", None)
        if close:
            close()


def _hub_sources(env, opener, readyz, timeout: float = 5.0):
    """``(payload, "")`` with the running hub's own table, or ``(None, why)``. Asked only of
    a ready hub. The route is admin-only, but a hub in its localhost dev posture answers it
    without a credential, so it is asked without one first; the admin credential follows
    a refusal only when the hub is on this machine. Never raises."""
    if opener is None or readyz is None or readyz.status != OK:
        return None, "no running hub answered /readyz"
    url = hub_url(env) + ENV_SOURCES_PATH
    admin = _hub_token(env, "JARVIS_ADMIN_TOKEN")
    attempts = [{"Accept": "application/json"}]
    if admin and is_loopback_url(url):
        attempts.append({"Accept": "application/json", "x-admin-token": admin})
    why = "the running hub refused the admin route"
    for headers in attempts:
        try:
            payload = _read_json(opener, url, headers, timeout)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                why = ("the running hub refused the admin token" if "x-admin-token" in headers else
                       "the admin credential is sent only to a hub on this machine" if admin else
                       "the running hub needs the admin token (JARVIS_ADMIN_TOKEN)")
                continue
            return None, f"the running hub answered {exc.code}"
        except Exception as exc:
            return None, f"the running hub could not be read ({type(exc).__name__})"
        if not isinstance(payload, dict) or not isinstance(payload.get("sources"), list):
            return None, "the running hub's reply is not a sources table"
        return payload, ""
    return None, why


def check_config_sources(root: Path, env=None, *, opener=None, readyz: Check | None = None) -> Check:
    """H273 — which layer supplies each configuration key: the process environment,
    then ``<root>/.env``, then the data-home ``.env``, the first one to set a key
    winning. Read from the running hub when it answers with the admin credential,
    else derived offline the way the hub loads it (``agents.core.env_provenance``).
    Names and layers only. A .env name is printed when the hub reads it, it carries
    Nerva's prefix, ``.env.example`` declares it, or it is a plain one-case name with a
    real value; anything else (value material from a mis-quoted multi-line value looks
    like that) is counted, never printed. Informational: ``ok`` unless such a name turns
    up or the table cannot be had, never a crash."""
    env = os.environ if env is None else env
    try:
        return _config_sources(Path(root), env, opener, readyz)
    except Exception as exc:  # advisory: a broken install still gets the rest of the report
        return _result("config_sources", False, f"provenance_unavailable:{type(exc).__name__}")


def _config_sources(root: Path, env, opener, readyz) -> Check:
    try:
        from agents.core import env_provenance as ep
    except Exception as exc:  # a broken install must still get the rest of the report
        return _result("config_sources", False, "provenance_unavailable", type(exc).__name__)
    hub, why = _hub_sources(env, opener, readyz)
    unreadable: list = []
    values: dict | None = {}
    conflicts: dict = {}
    refused: dict = {}
    roots: dict = {}
    if hub is not None:
        table = {row["key"]: {"layer": row.get("layer"), "shadowed": _layers(row.get("shadowed"))}
                 for row in hub["sources"] if isinstance(row, dict) and isinstance(row.get("key"), str)}
        # RB-2: the hub says which spelling supplied each of its variables
        spellings = {row["key"]: row["spelling"] for row in hub["sources"]
                     if isinstance(row, dict) and isinstance(row.get("key"), str)
                     and isinstance(row.get("spelling"), str) and _IDENTIFIER.match(row["spelling"])}
        files = hub.get("files") if isinstance(hub.get("files"), dict) else {}
        where = f"read from the running hub at {hub_url(env)}"
        detail = "; ".join(f"{ep.LABELS.get(layer, layer)} {info.get('path')} ({info.get('kind') or ('present' if info.get('present') else 'absent')})"
                           for layer, info in files.items() if isinstance(info, dict))
        if is_loopback_url(hub_url(env)):
            # The hub is on this machine: its files are here, and their values tell a name
            # from value material as they do in a prediction (the repo's value wins).
            for layer in (ep.USER_ENV, ep.REPO_ENV):
                info = files.get(layer)
                path = info.get("path") if isinstance(info, dict) else None
                if isinstance(path, str) and path:
                    values.update(ep.raw_values(path))
        else:
            values = None      # another machine's files: only names Nerva knows are shown
    else:
        where = f"predicted from this shell's environment ({why})"
        profile_env = ep.profile_env_file(env)
        if profile_env is not None:
            # H689b — a profile's hub reads its own root's .env and neither shared file.
            table = ep.derive(None, profile_env, env)
            spellings, conflicts, refused, roots = ep.derive_alias(None, profile_env, env)
            detail = (f"profile .env {_file_state(ep, profile_env)}; the repo and data-home .env are "
                      f"{ep.PROFILE_NOT_READ}")
            sources = (("user_env", profile_env),)
        else:
            repo_env = root / ".env"
            table = ep.derive(repo_env, _home_env, env)
            spellings, conflicts, refused, roots = ep.derive_alias(repo_env, _home_env, env)
            home = _home_env(ep.after_repo_layer(repo_env, env))
            detail = f"repo .env {_file_state(ep, repo_env)}; data-home .env {_file_state(ep, home)}"
            sources = (("repo_env", repo_env), ("user_env", home))
        for _label, path in reversed(sources):          # the first layer's value wins, as in the load
            if path is not None:
                values.update(ep.raw_values(path))
        unreadable = [label for label, path in sources if path is not None and _not_utf8(path)]
        if ep.dotenv_disabled(env):
            detail += "; PYTHON_DOTENV_DISABLED is set: no .env file is loaded"
    names = hub_env_names(root)
    declared = declared_env_names(root)
    rows, withheld, unseen = [], 0, 0
    old_spelling: dict = {}
    for key, row in sorted(table.items()):
        known = key in names or key in declared or (key.startswith(CONFIG_PREFIXES)
                                                     and bool(_IDENTIFIER.match(key)))
        in_file = row["layer"] in (ep.REPO_ENV, ep.USER_ENV) or bool(row["shadowed"])
        if not (in_file or known):
            continue
        if not known and values is None:
            unseen += 1
            continue
        if not known and not _plain_name(key, values.get(key)):
            withheld += 1
            continue
        item = {"key": key, "layer": row["layer"], "shadowed": list(row["shadowed"])}
        note = ep.note_for(key, row["layer"])
        if note:
            item["note"] = note
        preferred = ep.env_alias.preferred_name(key)
        if preferred and spellings.get(key, key) != preferred:
            old_spelling[key] = preferred   # RB-2: supplied as JARVIS_<X>; NERVA_<X> is preferred
        rows.append(item)
    counts = {layer: sum(1 for row in rows if row["layer"] == layer)
              for layer in (ep.PROCESS, ep.REPO_ENV, ep.USER_ENV, ep.RUNTIME)}
    reason = (f"{len(rows)} key{'s' if len(rows) != 1 else ''}: {counts[ep.PROCESS]} process environment, "
              f"{counts[ep.REPO_ENV]} repo .env, {counts[ep.USER_ENV]} data-home .env")
    if counts[ep.RUNTIME]:
        reason += f", {counts[ep.RUNTIME]} set while running"
    if unseen:
        reason += (f"; {unseen} other .env key{'s' if unseen != 1 else ''} not shown: the hub is on "
                   f"another machine, so only names Nerva knows are shown")
    overriding = sum(1 for row in rows if row["layer"] == ep.PROCESS and row["shadowed"])
    if overriding:
        reason += (f"; {overriding} key{'s' if overriding != 1 else ''} set in the process environment "
                   f"override{'' if overriding != 1 else 's'} a .env value")
    deprecated = len(old_spelling)
    if deprecated:
        reason += (f"; {deprecated} key{'s' if deprecated != 1 else ''} use the deprecated JARVIS_ spelling "
                   f"(still honoured; NERVA_<X> is the preferred spelling of every JARVIS_<X>)")
    status = OK
    stale = _unread_file_names(rows, ep)
    if stale:
        # H264: a .env line with Nerva's prefix that nothing reads — a typo or a line an
        # older build read. The hub ignores it; the owner is told which variable was meant.
        status = WARN
        named = ", ".join(item["name"] + (f" (did you mean {item['did_you_mean']}?)" if item["did_you_mean"] else "")
                          for item in stale)
        reason = (f"unread_env_names:{len(stale)} — {named}: set in a .env file but nothing reads "
                  f"{'it' if len(stale) == 1 else 'them'} (`nerva config env` lists every variable). " + reason)
    if unreadable:
        status = WARN
        reason = f"env_not_utf8:{','.join(unreadable)} — the hub's load fails on it. " + reason
    if withheld:
        status = WARN
        reason = (f"withheld_env_names:{withheld} — {withheld} .env key{'s' if withheld != 1 else ''} not "
                  f"shown: not a name Nerva reads or .env.example declares, nor a plain one-case name with "
                  f"a value (an unquoted or mis-escaped multi-line value may produce such keys). " + reason)
    if roots:
        # RB-2: a path-typed variable written out as the filesystem root. The hub starts on
        # it (it is the operator's to choose) and says so; so does the doctor.
        status = WARN
        named = "; ".join(f"{', '.join(names)} in the {ep.LABELS.get(layer, layer)}"
                          for layer, names in sorted(roots.items()))
        reason = (f"env_root_path:{','.join(sorted({n for names in roots.values() for n in names}))} — "
                  f"{named}: set to the filesystem root, so everything on this machine is inside it. "
                  + reason)
    if conflicts:
        # RB-2: one layer sets a hub variable under both spellings, differently. The hub
        # refuses to start on that, so this is the one red row this check has.
        status = FAIL
        named = "; ".join(f"{', '.join(names)} in the {ep.LABELS.get(layer, layer)}"
                          for layer, names in sorted(conflicts.items()))
        reason = (f"env_spelling_conflict:{','.join(sorted({n for names in conflicts.values() for n in names}))} — "
                  f"NERVA_<X> and JARVIS_<X> are one variable, and {named} "
                  f"{'is' if sum(map(len, conflicts.values())) == 1 else 'are'} set under both spellings "
                  f"with different values: the hub refuses to start. Keep one line; if one of them "
                  f"comes from the container image, the compose file, the service unit or a start "
                  f"script, override it under the spelling that launcher uses (JARVIS_<X>). " + reason)
    if refused:
        # RB-2: a path or a credential a .env builds from a ${...} reference to nothing. The
        # hub refuses these too (python-dotenv silently dropped that part of the value).
        status = FAIL
        why = {ep.PATH_UNSET: "a path built from a reference nothing sets",
               ep.CREDENTIAL_UNSET: "a credential with a reference nothing sets"}
        named = "; ".join(f"{name} in the {ep.LABELS.get(layer, layer)} ({why.get(kind, kind)})"
                          for layer, found in sorted(refused.items()) for name, kind in sorted(found.items()))
        reason = (f"env_reference_to_nothing:{','.join(sorted({n for found in refused.values() for n in found}))}"
                  f" — {named}. The hub refuses to start; set the variable the reference names, give it a "
                  f"default (${{NAME:-value}}) or write the value out. " + reason)
    data = {"sources": rows, "labels": dict(ep.LABELS)}
    if old_spelling:
        data["deprecated_spellings"] = old_spelling      # {the name set: the name to use}
    if stale:
        data["unread"] = stale                           # H264: [{name, did_you_mean}]
    if conflicts:
        data["spelling_conflicts"] = {layer: list(names) for layer, names in sorted(conflicts.items())}
    if refused:
        data["references_to_nothing"] = {layer: dict(found) for layer, found in sorted(refused.items())}
    if roots:
        data["root_paths"] = {layer: list(names) for layer, names in sorted(roots.items())}
    return Check("config_sources", status, reason, f"{where}; {detail}", data=data)


def _unread_file_names(rows, ep) -> list:
    """H264 — the rows a .env file supplies whose name carries Nerva's prefix and that the
    declared registry does not know (``agents.core.env_registry.unread``). Never raises."""
    try:
        from agents.core import env_registry
    except Exception:  # noqa: BLE001 — a broken install still gets the rest of the row
        return []
    names = [row["key"] for row in rows if row["layer"] in (ep.REPO_ENV, ep.USER_ENV)]
    try:
        return env_registry.unread(names)
    except Exception:  # noqa: BLE001
        return []


def _layers(value) -> list:
    """A hub row's ``shadowed``: a list of layer names, anything else read as none."""
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _plain_name(key: str, value) -> bool:
    """An undeclared .env key the doctor may print: a one-case identifier with a value,
    an empty one included (a placeholder for another tool). What looks like value
    material is counted instead: a key shaped like a digest or a seed (``_VALUE_SHAPED``),
    a value that is only ``=`` padding (the tail of a base32 or base64 line), and a key
    with no ``=`` at all."""
    if not (_SHOWN_NAME.match(key) and isinstance(value, str)) or _VALUE_SHAPED.match(key):
        return False
    return value == "" or value.strip("=") != ""


def check_model_roles(env=None) -> Check:
    """H277: which model does which job — read from the environment only (offline).

    One line per role. A role whose provider id is not a provider profile, or not one it
    can use, a legacy variable shadowed by its ``JARVIS_ROLE_*`` name, or a variable the
    role ignores (``JARVIS_ROLE_MAIN_*``, the deep slot's provider) makes the row ``warn``;
    so does a vision setup ``resolve_vlm_config`` refuses (the vision line is that function's
    own verdict, its locality ``VLMConfig.is_local``). It never fails the doctor. The judge's runtime gates (safe mode, strict-local, the
    cloud-fallback setting, the H378 guards) are applied when an approval is queued and
    shown on ``/api/actions/pending``; this row lists only what the environment chose.
    """
    try:
        from agents.core.llm import model_roles

        rows = model_roles.describe(env)
    except Exception as exc:  # noqa: BLE001 — the doctor must run in a broken install
        return Check("model_roles", SKIP, "model_roles_unavailable", type(exc).__name__)
    lines, attention = [], []
    for row in rows:
        name, reason = row["role"], row.get("reason", "")
        if row["error"]:
            attention.append(f"{name}:{reason}")
            lines.append(f"{name}: off ({reason}: {row.get('detail', '')})")
            continue
        if name == "main":
            text = "main: settings llm.* (not env-selectable)"
        elif not row["configured"]:
            text = f"{name}: off ({reason})"
            if name == "vision" and reason not in ("", "vlm_disabled"):
                attention.append(f"{name}:{reason}")   # set up, but every consumer refuses it
        else:
            where = {True: "local", False: "remote"}.get(row["local"], "local backend")
            policy = f", {row['data_policy']}" if row["data_policy"] else ""
            source = row["source"].get("model", "default")
            text = f"{name}: {row['provider'] or 'router'}/{row['model']} ({where}{policy}) [{source}]"
            if name == "approval_judge" and row["provider"] == "lm-studio" and row["model"] != "active":
                text += ("; may load a second model next to the main one "
                         "(JARVIS_ROLE_APPROVAL_JUDGE_MODEL=active reuses the loaded one)")
        if name == "video":
            text += f" — {row['note']}"
        if row["ignored"]:
            attention.append(f"{name}:ignored")
            text += f"; ignored: {', '.join(row['ignored'])}"
        lines.append(text)
    detail = "; ".join(lines)
    if attention:
        return _result("model_roles", False, "model_roles_attention:" + ",".join(attention), detail)
    return _result("model_roles", True, "roles_ok", detail)


def _hub_environ(root: Path, env) -> dict:
    """*env* as the hub has it after its start: each ``.env`` file it reads laid under it,
    and the administrator's pins over it. Holds values: only names and verdicts are shown."""
    from agents.core import env_provenance as ep
    from agents.core import managed_scope

    env = os.environ if env is None else env
    own = ep.profile_env_file(env)
    if own is not None:
        merged = ep.after_repo_layer(own, env)
    else:
        merged = ep.after_repo_layer(Path(root) / ".env", env)
        merged = ep.after_repo_layer(_home_env(merged), merged)
    pins = managed_scope.env_pins(env, strict=False)
    merged.update({name: value for name, value in pins.items() if name not in ep.FROM_PROCESS_ONLY})
    return merged


def _set_only_in_the_hub(config: Check | None, env) -> list:
    """The names this row depends on that the running hub has from its own process
    environment and this shell does not (a service unit sets them, for example)."""
    env = os.environ if env is None else env
    rows = (config.data or {}).get("sources", []) if config else []
    return [row["key"] for row in rows if row["layer"] == "process" and row["key"] not in env
            and row["key"] in ("JARVIS_TASK_MEDIATION", "JARVIS_ACTION_KERNEL", "JARVIS_AUDIT_KEY", "JARVIS_KEY_DIR")]


def check_task_mediation(root: Path, env=None, *, config: Check | None = None) -> Check:
    """DRA-59 — would ``JARVIS_TASK_MEDIATION=enforce`` work on this install, before it is
    turned on, and does the mode that is on admit anything? See
    ``agents/core/autonomy/mediation_preflight.py``; it changes nothing on disk."""
    try:
        from agents.core.autonomy.mediation_preflight import preflight

        merged = _hub_environ(root, env)
        found = preflight(merged, resolve_data_root(root, merged))
    except Exception as exc:  # noqa: BLE001 — the doctor must run in a broken install
        return Check("task_mediation", SKIP, "mediation_check_unavailable", type(exc).__name__)
    if not found.mode:
        return Check("task_mediation", FAIL, "mode_unreadable",
                     "JARVIS_TASK_MEDIATION is not one of off, hold or enforce: the hub refuses to start")
    waiting = f"{len(found.set_aside)} older tasks and {len(found.waiting)} waiting cards would be refused"
    if not found.judged:
        waiting = "older tasks not judged"
    facts = [
        {"off": "JARVIS_TASK_MEDIATION is off, so nothing is refused today; this is what enforce would meet",
         "hold": "JARVIS_TASK_MEDIATION=hold refuses every new task that needs a signed record, and runs none",
         "enforce": "JARVIS_TASK_MEDIATION=enforce"}[found.mode],
        f"Action Kernel (JARVIS_ACTION_KERNEL) {'on' if found.kernel_on else 'off'}",
        "signing key " + {"present": f"in {found.key_source}", "none_yet": "not made yet (the hub makes it at its first "
                          f"start, in {found.key_source})"}.get(found.key, f"{found.key}: {found.key_source}"),
        "head file " + {"present": "readable", "none_yet": "not made yet (the first start in hold or enforce makes "
                        "it)"}.get(found.head, found.head),
        waiting,
        f"request kinds that cannot be signed: {len(found.refused_kinds)}",
    ]
    if found.server_tools:
        facts.append("tools from connected servers, admitted only while their server is connected: "
                     + ", ".join(found.server_tools[:6])
                     + (f" and {len(found.server_tools) - 6} more" if len(found.server_tools) > 6 else ""))
    unseen = _set_only_in_the_hub(config, env)
    if unseen:
        facts.append(f"the running hub gets {', '.join(unseen)} from its own environment, which this shell does not "
                     "have: run the doctor with the same values")
    before = "before enforce: " if found.mode == "off" else ""
    data = {"mode": found.mode, "checked_for": found.target, "problems": [problem.code for problem in found.problems],
            "steps": [f"{before}{problem.text}: {problem.fix}" for problem in found.problems]}
    detail = "; ".join(facts)
    if not found.problems:
        return Check("task_mediation", OK, "off:enforce_would_work" if found.mode == "off" else f"{found.mode}_ready",
                     detail, data)
    codes = ",".join(data["problems"])
    if found.mode == "off":
        return Check("task_mediation", OK, f"off:enforce_not_ready:{codes}", detail, data)
    return Check("task_mediation", WARN, f"not_ready:{codes}", detail, data)


def check_smoke(root: Path, *, enabled: bool, run=None) -> Check:
    if not enabled:
        return Check("smoke", SKIP, "skipped", "pass --smoke to run it (~30s)")
    venv_py = bootstrap.venv_python(root)
    if not venv_py.exists():
        return _result("smoke", False, "venv_missing")
    kwargs = {"run": run} if run is not None else {}
    try:
        payload = bootstrap.run_install_smoke(venv_py, root, **kwargs)
    except bootstrap.BootstrapError as exc:
        return _result("smoke", False, exc.reason, exc.detail)
    return _result("smoke", True, "ok", f"{payload.get('agents')} agents")


def _hub_package_problem(root: Path):
    """What is wrong with a package of the hub's own interpreter, found as a file: nothing in
    the venv runs (``_hub_packages``). ``ocr-check`` is the command that loads them."""
    where = _hub_packages(root)
    finder = (functools.partial(importlib.machinery.PathFinder.find_spec, path=where["path"])
              if where["scope"] == "hub_venv" else importlib.util.find_spec)

    def problem(name: str) -> str:
        if finder(name) is not None:
            return ""
        return "is not installed" + (f" as far as the doctor can read ({where['gap']})" if where["gap"] else "")

    return problem


def check_ocr(env=None, *, root: Path = REPO_ROOT, which=shutil.which, run=subprocess.run,
              package=None) -> Check:
    """Advisory: are the parts there that Workspace reads scanned PDFs with? The rules are
    ``agents.core.workspace.ocr_parts``, shared with ``ocr-check``. OCR that is simply off is
    no warning; OCR that is on and cannot run is."""
    try:
        from agents.core.workspace import ocr_parts

        # the running interpreter when there is no hub venv (a container image, for example)
        venv_py = bootstrap.venv_python(root)
        found = ocr_parts.look(
            _hub_environ(root, env), package=package or _hub_package_problem(root), windows=_is_windows(),
            python=str(venv_py if venv_py.exists() else sys.executable), which=which, run=run)
    except Exception as exc:  # noqa: BLE001 - the doctor must run in a broken install
        return Check("ocr", SKIP, "ocr_check_unavailable", type(exc).__name__)
    off = [part.part for part in found.settings_off]
    facts = [f"{found.engine}={found.program}; languages={found.languages}"] if found.engine else []
    facts += found.notes
    wrong = list(found.missing)
    if ocr_parts.KILLABLE in off and ocr_parts.OCR not in off:
        wrong += found.settings_off           # asked for, and it would not run
    elif off:
        facts.append(f"OCR is turned off here: {' and '.join(off)}")
    if wrong:
        facts = [f"{part.part} {part.why}" for part in wrong] + facts
        steps = {"steps": [f"to read scanned PDFs: {part.fix}" for part in wrong]}
        if not found.program and len(found.missing) > len(ocr_parts.PACKAGES):      # nothing is there
            return Check("ocr", WARN, "ocr_unavailable", "; ".join(facts), steps)
        names = "+".join(part.part.replace(" ", ":") for part in wrong)
        return Check("ocr", WARN, f"ocr_partial:missing_{names}", "; ".join(facts), steps)
    return Check("ocr", OK, f"ocr_ready:{found.engine}", "; ".join(facts))


def check_search_indexes(root: Path, env=None) -> Check:
    """H693 — whether the word indexes beside the saved chats and the facts are in step. Never a
    FAIL: both are made from the text, no message is lost with them, and a search that finds
    one out of step reads the text itself."""
    try:
        target = resolve_data_root(root, env)
        from agents.core.memory import index_health
        found = index_health.report(target)
    except Exception as exc:  # noqa: BLE001 — a broken install has rows of its own above
        return Check("search_indexes", SKIP, "skipped:unreadable", type(exc).__name__)
    said = ", ".join(f"{name} {state}" for name, state in found.items())
    if not {index_health.STALE, index_health.DAMAGED} & set(found.values()):
        return Check("search_indexes", OK, "current", said)
    return Check("search_indexes", WARN, "search_index_not_current", said, data={"indexes": found, "steps": [
        "nothing you saved is lost: until the index is made again, a search reads the saved text itself",
        "the chats' index is made again by the next search, the facts' index when the hub starts",
        "to do it now for the chats: stop the hub, then python -m scripts.chat_index rebuild <data root>"]})


def check_ai_graph(root: Path) -> Check:
    """Advisory code-graph sync check against docs/ai_graph.json when present."""
    graph_path = Path(root) / "docs" / "ai_graph.json"
    if not graph_path.is_file():
        return Check("ai_graph", SKIP, "skipped:no_graph", "docs/ai_graph.json not present")
    try:
        from scripts.ai_graph import verify_fast

        verdict = verify_fast(root=Path(root), graph_path=graph_path)
    except Exception as exc:  # noqa: BLE001 — broken install or malformed JSON
        return _result("ai_graph", False, "ai_graph_stale", f"{type(exc).__name__}: {exc}")
    if verdict.get("in_sync"):
        return _result(
            "ai_graph",
            True,
            "ai_graph_in_sync",
            f"{verdict.get('module_count', 0)} modules, {verdict.get('skill_count', 0)} skills",
        )
    drift = (
        len(verdict.get("added_modules") or ())
        + len(verdict.get("removed_modules") or ())
        + len(verdict.get("added_skills") or ())
        + len(verdict.get("removed_skills") or ())
    )
    return _result(
        "ai_graph",
        False,
        "ai_graph_stale",
        f"{drift} structural change(s); run python scripts/ai_graph.py build",
    )


# ── report ─────────────────────────────────────────────────────────
def _canonical_env(env):
    """RB-2 — ``NERVA_<X>`` is the preferred spelling of every ``JARVIS_<X>``, and the checks
    below read the ``JARVIS_`` names. Importing the hub's core package folds this process's
    environment; a mapping handed in is folded into a copy. A broken install that cannot
    import it is checked on the ``JARVIS_`` names alone."""
    try:
        from agents.core import env_alias
    except Exception:  # noqa: BLE001  (a broken install must still get its report)
        return env
    return env if env is None else env_alias.normalized(env)


def run_doctor(root: Path = REPO_ROOT, *, env=None, opener=None,
               smoke: bool = False, providers: bool = False, run=None, version_info=None) -> DoctorReport:
    """``opener`` stands in for every request (tests); left out, the hub is reached only
    through ``hub_open`` and the local runtime probes through urllib's own opener."""
    root = Path(root)
    env = _canonical_env(env)
    to_hub = opener or hub_open
    readyz = check_readyz(to_hub, env=env)
    config = check_config_sources(root, env, opener=to_hub, readyz=readyz)
    how = installed(root, env)
    venv = check_venv(root, how)
    checks = [
        check_python(version_info),
        venv,
        check_packages(root, venv, how),
        check_locks(root),
        check_unfinished_update(root, env),
        check_bind(env),
        check_data_root(root, env),
        check_install_method(how),
        check_runtimes(opener or urllib.request.urlopen),
        readyz,
        check_running_hub(root, to_hub, readyz=readyz, env=env),
        check_runtime_resolves(to_hub, readyz=readyz, env=env),
        check_provider_keys(to_hub, readyz=readyz, env=env, enabled=providers),
        check_voice(to_hub, readyz=readyz, env=env),
        config,
        check_model_roles(env),
        check_task_mediation(root, env, config=config),
        check_smoke(root, enabled=smoke, run=run),
        check_data_root_private(root, env),
        check_host_resources(root, env),
        check_ocr(env, root=root),
        check_search_indexes(root, env),
        check_ai_graph(root),
        check_installed_advisories(root, env),   # H500: advisory, never a FAIL
        check_way_out(env),
        *check_host_posture(root, env),   # H501: advisory, never a FAIL
    ]
    add_fixes(checks, how, root)
    ok = all(c.status != FAIL for c in checks)
    return DoctorReport(ok=ok, root=str(root), checks=checks)


def format_report(report: DoctorReport) -> str:
    lines = [f"Nerva doctor — {report.root}"]
    for c in report.checks:
        mark = {OK: "ok  ", FAIL: "FAIL", WARN: "warn", SKIP: "skip"}[c.status]
        tail = f"  ({c.detail})" if c.detail else ""
        lines.append(f"[{mark}] {c.name:<19} {c.reason}{tail}")
        if help_for(c):
            lines.append(f"         see {help_for(c)}")
        lines.extend(f"         fix: {step}" for step in (c.data or {}).get("fix", []))
        if c.name == "install_method" and c.status == OK:
            lines.extend(f"         update: {step}" for step in c.data["install"]["update"])
            lines.extend(f"         note: {note}" for note in [c.data["install"]["note"]] if note)
        lines.extend(f"         - {step}" for step in (c.data or {}).get("steps", []))
        lines.extend(_provider_lines((c.data or {}).get("providers", [])))
        labels = c.data.get("labels", {}) if c.data else {}
        renamed = c.data.get("deprecated_spellings", {}) if c.data else {}
        for row in (c.data or {}).get("sources", []):
            ignored = ", ".join(labels.get(layer, layer) for layer in row["shadowed"])
            lines.append(f"         {row['key']:<28} <- {labels.get(row['layer'], row['layer'])}"
                         + (f" (ignored: {ignored})" if ignored else "")
                         + (f" [deprecated spelling: use {renamed[row['key']]}]" if row["key"] in renamed else "")
                         + (f" [{row['note']}]" if row.get("note") else ""))
    lines.append("verdict: " + ("healthy" if report.ok else "NOT healthy — fix the FAIL rows"))
    return "\n".join(lines)


def main(argv=None, *, env=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python scripts/doctor.py",
        description="Check a Nerva install: interpreter, venv, locks, bind, data root, "
                    "runtimes, /readyz, and whether the configured model route resolves. "
                    "Changes nothing.",
    )
    parser.add_argument("--root", default=str(REPO_ROOT))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--smoke", action="store_true",
                      help="also run the install smoke in the venv (~30s)")
    mode.add_argument("--local-pilot", action="store_true",
                      help="read-only local model, fallback and MCP memory prerequisites; no inference")
    mode.add_argument("--providers", action="store_true",
                      help="also ask each configured provider, through the running hub, whether its key works "
                           "(one free request per key; nothing is generated)")
    mode.add_argument("--fix-acl", action="store_true",
                      help="restrict the runtime-data root DACL on Windows (directory only, never /T)")
    mode.add_argument("--ack", metavar="ADVISORY_ID",
                      help="acknowledge a known-compromised release still installed here: the hub stops "
                           "warning about it at start; the no_compromised_pkg row keeps listing it")
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    args = parser.parse_args(argv)

    if args.ack is not None:
        outcome = ack_advisory(Path(args.root), args.ack, env)
        if args.json:
            print(json.dumps(outcome, indent=2, sort_keys=True))
        else:
            mark = "ok" if outcome["ok"] else "FAIL"
            said = (", ".join(outcome["releases"]) if outcome.get("releases")
                    else "known: " + ", ".join(outcome["known"]) if outcome.get("known")
                    else outcome.get("detail") or (f"read {outcome['read']}" if outcome.get("read") else ""))
            print(f"[{mark}] no_compromised_pkg: {outcome['status']} {outcome.get('id', '')}"
                  + (f" ({said})" if said else ""))
        return ACK_EXIT.get(outcome["status"], 1)
    if args.fix_acl:
        outcome = fix_data_root_acl(Path(args.root), env)
        if args.json:
            print(json.dumps(outcome, indent=2, sort_keys=True))
        else:
            mark = "ok" if outcome["ok"] else "FAIL"
            print(f"[{mark}] data_root_private: {outcome['reason']} ({outcome['detail']})")
        return 0 if outcome["ok"] else 1
    if args.local_pilot:
        report = run_local_pilot(Path(args.root), env=env)
        payload = {**report.to_dict(), "mode": "local_pilot", "inference_tested": False,
                   "memory_read_tested": False, "agent_routing_tested": False}
        print(json.dumps(payload, indent=2, sort_keys=True) if args.json else format_local_pilot(report))
        return 0 if report.ok else 1
    report = run_doctor(Path(args.root), env=env, smoke=args.smoke, providers=args.providers)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(format_report(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
