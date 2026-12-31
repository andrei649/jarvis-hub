"""One-step native install for Nerva — the top of the activation funnel.

``install.sh`` / ``INSTALL.bat`` are thin wrappers around this file: they only find an
interpreter (and, for the hosted one-liner, ``git clone`` the checkout) and then hand
over here. Everything below is **stdlib-only** so it runs before a single dependency
is installed, and it must stay parseable by an *old* interpreter so the version-floor
refusal is a readable message instead of a SyntaxError.

What a run does, in order (each step is a plain function so ``tests/test_bootstrap_script.py``
can drive it with fakes — no network, no real subprocess beyond ``python -c``):

1. ``check_python``      — refuses anything below :data:`PYTHON_FLOOR` (3.12) with a
                            named reason (``python_too_old:3.11<3.12``).
2. ``ensure_venv``       — creates ``.venv`` once; idempotent on re-runs. One whose Python
                            does not start any more is kept beside it under another name
                            and made again (H623).
3. ``pip_install_locked``— ``pip install --require-hashes -r requirements-beta.lock``
                            (the hash-pinned lock, never the loose ``.txt``, unless the
                            operator passes ``--unlocked``).
4. ``start_clock``       — ``scripts/start_activation_clock.py`` inside the venv: the time
                            to the first accepted action counts from this installation.
                            Never resets a clock and never fails the install.
   ``partner_settings``  — only with ``--partner``, between steps 4 and 5:
                            ``scripts/partner_settings.py`` inside the venv asks which agents
                            may use the plugins that send something out, writes the stricter
                            settings of a design-partner install and checks them.
5. ``detect_runtimes``   — loopback-only probes for Ollama (:11434) and LM Studio
                            (:1234); report only, nothing is started or installed.
6. ``run_install_smoke`` — ``scripts/install_smoke.py --json`` inside the venv
                            (real boot, ``/readyz``, one deterministic fake turn).
7. ``print_next_step``   — the one line that ends inside the Command Center.

Invariants (MOONSHOT §5, local-first by default):

* the bootstrap never writes a bind other than ``127.0.0.1`` — without ``--partner`` it
  writes **no** config at all, and the environment it hands to the smoke pins ``JARVIS_HOST`` to loopback
  (``subprocess_env``);
* it never writes, prompts for, or echoes a cloud API key; the audit key that ``--partner``
  makes is made in the child, goes into the ``.env`` file and is never in its answer;
* every failure is a named reason on stderr and a non-zero exit — no half-installed
  state is reported as success.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import shlex
import shutil
import subprocess  # nosec B404 - fixed argv only, no shell; the installer runs pip and the smoke test
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

PYTHON_FLOOR = (3, 12)
VENV_DIR = ".venv"
LOCK_FILE = "requirements-beta.lock"
LOOSE_REQUIREMENTS = "requirements-beta.txt"
SMOKE_SCRIPT = os.path.join("scripts", "install_smoke.py")
CLOCK_SCRIPT = os.path.join("scripts", "start_activation_clock.py")
CLOCK_TIMEOUT = 120
PARTNER_SCRIPT = os.path.join("scripts", "partner_settings.py")

LOOPBACK_HOST = "127.0.0.1"
NEXT_STEP_URL = "http://127.0.0.1:8080/v2"

# Local model runtimes we look for. Loopback only — the bootstrap never probes the
# network, and a runtime on another box is a PHONE_ACCESS/LAN decision, not ours.
RUNTIME_PROBES = (
    ("ollama", "http://127.0.0.1:11434/api/tags"),
    ("lm_studio", "http://127.0.0.1:1234/v1/models"),
)

# Environment keys that must never be written or echoed by this script. They are only
# used to *scrub* the child environment for the smoke run so a stray key in the
# operator's shell cannot turn the install smoke into a cloud hop.
_CLOUD_KEY_SUFFIXES = ("_API_KEY", "_TOKEN_SECRET")
_CLOUD_KEY_NAMES = frozenset({
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY",
    "MISTRAL_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY",
})


class BootstrapError(RuntimeError):
    """A step failed with a *named* reason (``reason`` is machine-readable)."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(reason if not detail else f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


# ── 1. interpreter floor ───────────────────────────────────────────
def check_python(version_info=None) -> tuple:
    """Return ``(ok, reason)`` for the running interpreter (or *version_info*).

    The floor is :data:`PYTHON_FLOOR`; the reason names both versions so the message
    is actionable (``python_too_old:3.11<3.12``) and stable for tests.
    """
    vi = tuple(version_info or sys.version_info)[:2]
    have = f"{vi[0]}.{vi[1]}"
    want = f"{PYTHON_FLOOR[0]}.{PYTHON_FLOOR[1]}"
    if vi < PYTHON_FLOOR:
        return False, f"python_too_old:{have}<{want}"
    return True, f"python_ok:{have}"


# ── 2. venv ────────────────────────────────────────────────────────
def venv_python(root: Path) -> Path:
    """Path of the interpreter inside ``<root>/.venv`` for this OS (may not exist yet)."""
    root = Path(root)
    if os.name == "nt":
        return root / VENV_DIR / "Scripts" / "python.exe"
    return root / VENV_DIR / "bin" / "python"


def venv_nerva(root: Path) -> Path:
    """Path of the installed ``nerva`` console entry point inside ``<root>/.venv`` (H001)."""
    root = Path(root)
    if os.name == "nt":
        return root / VENV_DIR / "Scripts" / "nerva.cmd"
    return root / VENV_DIR / "bin" / "nerva"


def install_cli_entrypoint(root: Path) -> Path:
    """Install the ``nerva`` console entry point inside ``<root>/.venv`` (H001).

    Stdlib-only, Python 3.8 grammar safe, and confined strictly inside ``.venv`` so no
    editable pip build or extra top-level checkout file is needed.
    """
    root_path = Path(root)
    resolved_root = root_path.resolve()
    py_path = venv_python(resolved_root)
    sh_body = (
        "#!/bin/sh\n"
        f"export PYTHONPATH={shlex.quote(str(resolved_root))}${{PYTHONPATH:+:$PYTHONPATH}}\n"
        f"exec {shlex.quote(str(py_path))} -m agents.cli.nerva \"$@\"\n"
    )
    entry = venv_nerva(root_path)
    entry.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        sh_entry = root_path / VENV_DIR / "Scripts" / "nerva"
        for candidate in (entry, sh_entry):
            if os.path.islink(candidate):
                raise BootstrapError("venv_ownership_refused", "console entrypoint is a symlink")
        cmd_body = (
            "@echo off\n"
            "setlocal\n"
            "if defined PYTHONPATH (\n"
            f"  set \"PYTHONPATH={resolved_root};%PYTHONPATH%\"\n"
            ") else (\n"
            f"  set \"PYTHONPATH={resolved_root}\"\n"
            ")\n"
            "\"%~dp0python.exe\" -m agents.cli.nerva %*\n"
            "exit /b %ERRORLEVEL%\n"
        )
        entry.write_text(cmd_body, encoding="utf-8", newline="\n")
        sh_entry.write_text(sh_body, encoding="utf-8", newline="\n")
        return entry
    if os.path.islink(entry):
        raise BootstrapError("venv_ownership_refused", "console entrypoint is a symlink")
    entry.write_text(sh_body, encoding="utf-8", newline="\n")
    os.chmod(entry, 0o755)
    return entry


def _preflight_venv(root: Path) -> None:
    """Read the target tree with this interpreter before executing anything in it."""
    helper = Path(__file__).resolve().with_name("venv_ownership.py")
    try:
        spec = importlib.util.spec_from_file_location("_nerva_bootstrap_venv_ownership", helper)
        if spec is None or spec.loader is None:
            raise ImportError("venv ownership helper unavailable")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        report = module.preflight_venv(root)
    except (ImportError, OSError, ValueError) as exc:
        raise BootstrapError("venv_ownership_check_failed", type(exc).__name__) from exc
    if not isinstance(report, dict) or report.get("ok") is not True:
        reason = report.get("reason") if isinstance(report, dict) else "invalid ownership result"
        raise BootstrapError("venv_ownership_refused", str(reason))
    if report.get("state") == "ownership_unchecked_windows":
        print("[WARN] venv ownership unchecked on Windows: native ACL validation is unavailable.",
              file=sys.stderr)


def _anchor_macos_venv(venv_dir: Path, python: str = sys.executable) -> dict:
    """Best-effort macOS TCC interpreter anchoring (H690). Stdlib-only and never raises."""
    if sys.platform != "darwin":
        return {"ok": True, "anchored": False, "reason": "not_macos"}
    helper = Path(__file__).resolve().parent.parent / "agents" / "core" / "macos_tcc_anchor.py"
    if not helper.is_file():
        return {"ok": True, "anchored": False, "reason": "helper_missing"}
    try:
        spec = importlib.util.spec_from_file_location("_nerva_bootstrap_macos_tcc_anchor", helper)
        if spec is None or spec.loader is None:
            return {"ok": True, "anchored": False, "reason": "spec_unavailable"}
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.anchor_venv_interpreter(venv_dir, python=python)
    except Exception:
        return {"ok": False, "anchored": False, "reason": "anchor_load_failed"}


def python_problem(python: Path, run=subprocess.run) -> str:
    """Why *python* does not start, or ``""``. ``-I -S``: nothing that is installed in the venv runs."""
    try:
        proc = run([str(python), "-I", "-S", "-c", "pass"], check=False, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return f"the Python in {VENV_DIR} does not start ({type(exc).__name__})"
    rc = getattr(proc, "returncode", 1)
    return f"the Python in {VENV_DIR} does not start (exit {rc})" if rc else ""


def _set_aside(venv_dir: Path, problem: str) -> None:
    """Keep a venv that cannot be used under another name: nothing in it is deleted."""
    aside = venv_dir.with_name(f"{venv_dir.name}.damaged-{time.strftime('%Y%m%d-%H%M%S')}")
    try:
        os.replace(venv_dir, aside)
    except OSError as exc:
        raise BootstrapError("venv_in_use", f"{problem}, and it cannot be moved aside "
                             f"({type(exc).__name__}): stop Nerva and run this again") from exc
    print(f"[WARN] {problem}: kept as {aside.name}, making a new one", file=sys.stderr)


def ensure_venv(root: Path, python: str = sys.executable, run=subprocess.run) -> tuple:
    """Create ``<root>/.venv`` with *python* unless it already exists.

    Returns ``(venv_python_path, created)``. Idempotent: a second call is a no-op
    that still returns the interpreter path. A venv whose interpreter does not start
    is set aside and made again (``venv_in_use`` when it cannot be moved). Raises :class:`BootstrapError`
    (``venv_create_failed``) when ``python -m venv`` exits non-zero or leaves no
    interpreter behind.
    """
    root = Path(root)
    target = venv_python(root)
    if os.path.islink(target) and not target.exists():     # that Python was removed or upgraded away
        _set_aside(root / VENV_DIR, f"the Python {VENV_DIR} was made with is gone")
    if os.path.lexists(root / VENV_DIR):
        _preflight_venv(root / VENV_DIR)
    if target.exists():
        problem = python_problem(target, run=run)
        if not problem:
            _anchor_macos_venv(root / VENV_DIR, python=python)
            install_cli_entrypoint(root)
            return target, False
        _set_aside(root / VENV_DIR, problem)
    proc = run([python, "-m", "venv", str(root / VENV_DIR)], check=False)
    rc = getattr(proc, "returncode", 1)
    if rc != 0:
        raise BootstrapError("venv_create_failed", f"python -m venv exited {rc}")
    if not target.exists():
        raise BootstrapError("venv_create_failed", f"no interpreter at {target}")
    _anchor_macos_venv(root / VENV_DIR, python=python)
    install_cli_entrypoint(root)
    return target, True


# ── 3. dependencies ────────────────────────────────────────────────
def pip_install_locked(venv_py: Path, root: Path, *, unlocked: bool = False,
                       run=subprocess.run) -> list:
    """Install the beta dependency set into the venv from the hash-pinned lock.

    Returns the argv that was executed (so callers/tests can inspect it). With
    ``unlocked=True`` the loose ``requirements-beta.txt`` is used instead — the
    escape hatch for a platform whose wheel is not in the universal lock; the
    report marks it so the choice is visible, never silent.
    """
    root = Path(root)
    if os.path.abspath(venv_py) != os.path.abspath(venv_python(root)):
        raise BootstrapError("venv_interpreter_mismatch", "interpreter is outside the bootstrap target")
    venv_py = venv_python(root)  # Execute the checked path, never a caller-supplied alias.
    _preflight_venv(root / VENV_DIR)
    lock = root / LOCK_FILE
    loose = root / LOOSE_REQUIREMENTS
    if unlocked:
        if not loose.exists():
            raise BootstrapError("requirements_missing", str(loose))
        argv = [str(venv_py), "-m", "pip", "install", "--quiet", "-r", str(loose)]
    else:
        try:
            lock_is_file = lock.is_file()
            lock_exists = os.path.lexists(lock)
        except OSError as exc:
            raise BootstrapError("requirements_lock_unreadable", str(lock)) from exc
        if not lock_is_file:
            reason = "requirements_lock_unreadable" if lock_exists else "requirements_missing"
            raise BootstrapError(reason, str(lock))
        argv = [str(venv_py), "-m", "pip", "install", "--quiet", "--require-hashes",
                "-r", str(lock)]
    proc = run(argv, check=False)
    rc = getattr(proc, "returncode", 1)
    if rc != 0:
        raise BootstrapError("pip_install_failed", f"pip exited {rc} ({argv[-1]})")
    return argv


# ── 4. the activation clock ────────────────────────────────────────
def start_clock(venv_py: Path, root: Path, *, run=subprocess.run) -> str:
    """Start the activation clock in the data folder the hub will use; say what happened.

    Runs before the smoke, so days spent on a failing check count as waiting. It binds
    nothing and calls nobody, so it gets the operator's own environment unchanged: that is
    what the hub starts with, and what decides its data folder. A measure never fails an
    install: a clock that did not start is named here, and the hub's first start makes one
    marked as inferred.
    """
    script = Path(root) / CLOCK_SCRIPT
    if not script.is_file():
        return "not_started:script_missing"
    try:
        proc = run([str(venv_py), str(script)], check=False, capture_output=True, text=True,
                   encoding="utf-8", errors="replace", cwd=str(root), timeout=CLOCK_TIMEOUT)
        if getattr(proc, "returncode", 1) == 0:
            return str(json.loads((proc.stdout or "").strip().splitlines()[-1])["clock"])
        said = (getattr(proc, "stderr", "") or "").strip().splitlines()
        return "not_started:" + (said[-1] if said else f"exit_{proc.returncode}")
    except (OSError, subprocess.SubprocessError, ValueError, LookupError, TypeError) as exc:
        return "not_started:" + type(exc).__name__


# ── the partner settings (only with --partner) ─────────────────────
def partner_settings(venv_py: Path, root: Path, *, grants=None, run=subprocess.run) -> dict:
    """Put the stricter settings of a design-partner install in place; return what the step says.

    It may ask a question, so it keeps this terminal (stdin and stderr) and has no time limit,
    and it gets the operator's own environment, which decides where the hub's files are. Raises
    :class:`BootstrapError` with the step's own reason: an install that was asked to be a
    partner's and is not must not end as a success.
    """
    script = Path(root) / PARTNER_SCRIPT
    if not script.is_file():
        raise BootstrapError("partner_script_missing", str(script))
    argv = [str(venv_py), str(script)] + ([] if grants is None else ["--grants=" + grants])
    try:
        proc = run(argv, check=False, stdout=subprocess.PIPE, text=True, encoding="utf-8",
                   errors="replace", cwd=str(root))
        said = json.loads((proc.stdout or "").strip().splitlines()[-1])
        ok = said["ok"] is True and proc.returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError, LookupError, TypeError) as exc:
        raise BootstrapError("partner_no_answer", type(exc).__name__) from exc
    if not ok:
        raise BootstrapError("partner_" + str(said.get("reason", "failed")), str(said.get("detail", "")))
    return said


# ── 5. runtimes / hardware (report only) ───────────────────────────
def detect_runtimes(opener=urllib.request.urlopen, timeout: float = 1.5,
                    probes=RUNTIME_PROBES) -> list:
    """Probe the loopback model runtimes; never raises, never starts anything.

    Each entry: ``{"name", "url", "reachable", "reason"}`` where *reason* names why a
    runtime is not reachable (``connection_refused``, ``http_status:500``,
    ``timeout``) — the doctor surfaces the same rows.
    """
    found = []
    for name, url in probes:
        row = {"name": name, "url": url, "reachable": False, "reason": ""}
        try:
            resp = opener(url, timeout=timeout)
            status = getattr(resp, "status", None) or getattr(resp, "code", 200)
            try:
                close = getattr(resp, "close", None)
                if close:
                    close()
            except Exception:  # nosec B110 - pragma: no cover; closing a probe response is best effort, a failure here says nothing about reachability
                pass
            if int(status) == 200:
                row["reachable"] = True
                row["reason"] = "ok"
            else:
                row["reason"] = f"http_status:{status}"
        except urllib.error.HTTPError as exc:
            row["reason"] = f"http_status:{exc.code}"
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
                row["reason"] = "timeout"
            else:
                row["reason"] = "connection_refused"
        except (TimeoutError, OSError):
            row["reason"] = "timeout"
        except Exception as exc:  # pragma: no cover - defensive; probes must not raise
            row["reason"] = f"probe_error:{type(exc).__name__}"
        found.append(row)
    return found


def detect_gpu(which=shutil.which, machine=platform.machine, system=platform.system) -> dict:
    """Best-effort accelerator hint for the report (no driver calls, no subprocess)."""
    if system() == "Darwin" and machine().lower() in ("arm64", "aarch64"):
        return {"kind": "apple_silicon", "reason": "ok"}
    if which("nvidia-smi"):
        return {"kind": "nvidia", "reason": "ok"}
    if which("rocm-smi") or which("rocminfo"):
        return {"kind": "amd_rocm", "reason": "ok"}
    return {"kind": "none_detected", "reason": "no_accelerator_tool_on_path"}


# ── 6. smoke ───────────────────────────────────────────────────────
def subprocess_env(base=None) -> dict:
    """Environment for child processes: loopback bind pinned, cloud keys scrubbed.

    The bootstrap never *writes* a bind; this is the only place it *sets* one, and
    it is always :data:`LOOPBACK_HOST`. Cloud keys are removed so the install smoke
    cannot become an accidental cloud hop, and so no key ever appears in our output.
    """
    env = dict(os.environ if base is None else base)
    for key in list(env):
        upper = key.upper()
        if upper in _CLOUD_KEY_NAMES or upper.endswith(_CLOUD_KEY_SUFFIXES):
            env.pop(key, None)
    env["JARVIS_HOST"] = LOOPBACK_HOST
    return env


def run_install_smoke(venv_py: Path, root: Path, *, run=subprocess.run, env=None) -> dict:
    """Run ``scripts/install_smoke.py --json`` in the venv and return its payload.

    Raises :class:`BootstrapError` with ``smoke_failed`` (non-zero exit) or
    ``smoke_output_unparseable`` (no JSON on stdout).
    """
    root = Path(root)
    argv = [str(venv_py), str(root / SMOKE_SCRIPT), "--json"]
    proc = run(argv, check=False, capture_output=True, text=True,
               env=subprocess_env(env), cwd=str(root))
    rc = getattr(proc, "returncode", 1)
    stdout = getattr(proc, "stdout", "") or ""
    if rc != 0:
        stderr = (getattr(proc, "stderr", "") or "").strip().splitlines()
        raise BootstrapError("smoke_failed", stderr[-1] if stderr else f"exit {rc}")
    start = stdout.find("{")
    if start < 0:
        raise BootstrapError("smoke_output_unparseable", "no JSON on stdout")
    try:
        payload = json.loads(stdout[start:])
    except ValueError as exc:
        raise BootstrapError("smoke_output_unparseable", str(exc)) from exc
    if payload.get("ok") is not True:
        raise BootstrapError("smoke_failed", "payload ok is not true")
    return payload


# ── 7. next step ───────────────────────────────────────────────────
def start_command(root: Path) -> str:
    return "START.bat" if os.name == "nt" else "./start.sh"


def setup_command() -> str:
    """The guided setup in a terminal, with the interpreter that has the dependencies."""
    return (r".venv\Scripts\python scripts\nerva.py setup" if os.name == "nt"
            else ".venv/bin/python scripts/nerva.py setup")


def cli_command() -> str:
    """The installed ``nerva`` console entry point inside ``.venv`` (H001)."""
    return r".venv\Scripts\nerva" if os.name == "nt" else ".venv/bin/nerva"


def print_next_step(url: str = NEXT_STEP_URL, root: Path = REPO_ROOT, out=None) -> str:
    """The single line an install ends on: how to start, and where the cockpit is."""
    out = out or sys.stdout
    text = (
        "Nerva is installed.\n"
        f"  Start it:   {start_command(root)}\n"
        f"  Then open:  {url}   (the Command Center; loopback only — see docs/PHONE_ACCESS.md "
        "for a second device)\n"
        f"  No browser: {setup_command()}   (starts it and sets it up in this terminal, also over SSH)\n"
        f"  CLI:        {cli_command()} --help\n"
        "  Check-up:   python scripts/doctor.py\n"
    )
    print(text, file=out, end="")
    return text


# ── orchestration ──────────────────────────────────────────────────
def bootstrap(root: Path, *, python: str = sys.executable, unlocked: bool = False,
              skip_smoke: bool = False, partner: bool = False, grants=None, run=subprocess.run,
              opener=urllib.request.urlopen, version_info=None) -> dict:
    """Run every step and return the report dict (``ok`` False on the first failure)."""
    root = Path(root)
    report = {
        "ok": False, "root": str(root), "steps": [], "python": "", "venv": "",
        "venv_created": None, "lock": "", "runtimes": [], "gpu": {}, "smoke": {},
        "next_step_url": NEXT_STEP_URL, "reason": "",
    }

    def step(name, ok, reason):
        report["steps"].append({"step": name, "ok": bool(ok), "reason": reason})

    ok, reason = check_python(version_info)
    report["python"] = reason
    step("python", ok, reason)
    if not ok:
        report["reason"] = reason
        return report

    try:
        venv_py, created = ensure_venv(root, python=python, run=run)
        report["venv"], report["venv_created"] = str(venv_py), created
        step("venv", True, "created" if created else "reused")

        argv = pip_install_locked(venv_py, root, unlocked=unlocked, run=run)
        report["lock"] = os.path.basename(argv[-1])
        step("deps", True, "installed_from:" + report["lock"])
    except BootstrapError as exc:
        step("venv" if exc.reason.startswith("venv") else "deps", False, exc.reason)
        report["reason"] = str(exc)
        return report

    step("clock", True, start_clock(venv_py, root, run=run))

    if partner:
        try:
            report["partner"] = partner_settings(venv_py, root, grants=grants, run=run)
            step("partner", True, "set" if report["partner"].get("changed") else "kept")
        except BootstrapError as exc:
            step("partner", False, exc.reason)
            report["reason"] = str(exc)
            return report

    report["runtimes"] = detect_runtimes(opener=opener)
    report["gpu"] = detect_gpu()
    reachable = [r["name"] for r in report["runtimes"] if r["reachable"]]
    step("runtimes", True, "found:" + ",".join(reachable) if reachable else "no_local_runtime")

    if skip_smoke:
        step("smoke", True, "skipped")
    else:
        try:
            report["smoke"] = run_install_smoke(venv_py, root, run=run)
            step("smoke", True, "ok")
        except BootstrapError as exc:
            step("smoke", False, exc.reason)
            report["reason"] = str(exc)
            return report

    report["ok"] = True
    return report


def _print_partner(partner: dict, out) -> None:
    """What the partner step did, in the words of the person who has to keep the key."""
    changed = partner.get("changed") or []
    lines = ["changed: " + ", ".join(changed) if changed else "everything was in place, nothing was changed",
             "settings file: " + str(partner.get("env_file"))]
    if partner.get("key_from") == "environment":
        lines.append("the audit key comes from the environment this ran in: whatever starts Nerva must have it too, "
                     "or it does not start")
    elif partner.get("key") != "kept":
        lines.append(("a new audit key is" if partner.get("key") == "made" else
                      "the key that signed your records so far is now the audit key,")
                     + " in that file, as NERVA_AUDIT_KEY. Keep a copy away from this computer; it is not shown here")
    grants = partner.get("grants") or []
    lines.append("agents named for plugins that send something out: " + (", ".join(grants) if grants else "none"))
    if not partner.get("asked"):
        lines.append("nobody was there to ask: run this again in a terminal, or give --grants")
    if partner.get("recorded") is False:
        lines.append("[WARN] the change could not be written to the audit log")
    if changed:
        lines.append("if Nerva is running, restart it")
    for line in lines:
        print("       " + line, file=out)


def _print_human(report: dict, out=None) -> None:
    out = out or sys.stdout
    for row in report["steps"]:
        mark = "ok  " if row["ok"] else "FAIL"
        print(f"[{mark}] {row['step']:<9} {row['reason']}", file=out)
    if report.get("partner"):
        _print_partner(report["partner"], out)
    for rt in report.get("runtimes", []):
        state = "reachable" if rt["reachable"] else rt["reason"]
        print(f"       runtime {rt['name']:<9} {state}", file=out)
    if not any(rt["reachable"] for rt in report.get("runtimes", [])):
        print("       no local model runtime found — install Ollama or LM Studio for "
              "local-first replies (Nerva still starts; cloud stays opt-in).", file=out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python scripts/bootstrap.py",
        description="Install Nerva natively: venv + locked deps + smoke, loopback only.",
    )
    parser.add_argument("--root", default=str(REPO_ROOT),
                        help="checkout to install into (default: this repo)")
    parser.add_argument("--unlocked", action="store_true",
                        help="install from requirements-beta.txt instead of the hash lock")
    parser.add_argument("--skip-smoke", action="store_true",
                        help="skip the install smoke (venv + deps only)")
    parser.add_argument("--partner", action="store_true",
                        help="also put the stricter settings of a design-partner install in place")
    parser.add_argument("--grants", metavar="PLUGIN:AGENT,...",
                        help="with --partner: which agent may use which plugin that sends something out, "
                             "such as social_x:veronica, or none (default: ask)")
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    args = parser.parse_args(argv)
    if args.grants is not None and not args.partner:
        parser.error("--grants needs --partner")

    extra = {"partner": True, "grants": args.grants} if args.partner else {}
    report = bootstrap(Path(args.root), unlocked=args.unlocked, skip_smoke=args.skip_smoke, **extra)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        _print_human(report)
        if report["ok"]:
            print_next_step(root=Path(args.root))
    if not report["ok"]:
        print("bootstrap failed: " + report["reason"], file=sys.stderr)
        if report["reason"].startswith("python_too_old"):
            print(f"Install Python {PYTHON_FLOOR[0]}.{PYTHON_FLOOR[1]}+ "
                  "(https://www.python.org/downloads/) and re-run.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
