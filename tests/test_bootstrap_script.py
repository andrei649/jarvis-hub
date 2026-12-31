"""scripts/bootstrap.py — the one-step native install (stdlib-only).

Hermetic: every subprocess is a recording fake, every HTTP probe a fake opener. Real are only
``python -c`` for the "parseable by an old interpreter" guard and, for ``--partner``, the clock
and partner scripts and one hub on a loopback port, over a data folder of their own.
"""

import io
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from scripts import bootstrap, partner_settings  # noqa: E402


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FakeRunner:
    """Records argv lists; creates the venv interpreter file when asked to."""

    def __init__(self, *, python_rc=0, venv_rc=0, pip_rc=0, smoke_rc=0, smoke_stdout=None, smoke_stderr=""):
        self.calls = []
        self.python_rc = python_rc
        self.venv_rc = venv_rc
        self.pip_rc = pip_rc
        self.smoke_rc = smoke_rc
        self.smoke_stdout = smoke_stdout
        self.smoke_stderr = smoke_stderr

    def __call__(self, argv, **kwargs):
        assert isinstance(argv, list), "argv must be a list — never a shell string"
        assert "shell" not in kwargs, "no shell=True, ever"
        self.calls.append({"argv": list(argv), **kwargs})
        if argv[1:3] == ["-m", "venv"]:
            if self.venv_rc == 0:
                target = bootstrap.venv_python(Path(argv[3]).parent)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("#!/bin/sh\n", encoding="utf-8")
            return FakeProc(self.venv_rc)
        if argv[1:4] == ["-I", "-S", "-c"]:                    # does the venv's own Python start
            return FakeProc(self.python_rc)
        if argv[1:4] == ["-m", "pip", "install"]:
            return FakeProc(self.pip_rc)
        if argv[1].endswith("install_smoke.py"):
            out = self.smoke_stdout
            if out is None:
                out = json.dumps({"ok": True, "agents": 17, "ready_status": 200})
            return FakeProc(self.smoke_rc, stdout=out, stderr=self.smoke_stderr)
        raise AssertionError(f"unexpected subprocess: {argv}")


def _refusing_opener(url, timeout=None):
    raise urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))


@pytest.fixture()
def root(tmp_path):
    (tmp_path / "requirements-beta.txt").write_text("fastapi\n", encoding="utf-8")
    (tmp_path / "requirements-beta.lock").write_text("# source-sha256: x\nfastapi==1\n", encoding="utf-8")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "install_smoke.py").write_text("# fake\n", encoding="utf-8")
    return tmp_path


# ── version floor ──────────────────────────────────────────────────
def test_check_python_refuses_3_11_with_named_reason():
    ok, reason = bootstrap.check_python((3, 11, 9, "final", 0))
    assert ok is False
    assert reason == "python_too_old:3.11<3.12"


def test_check_python_accepts_floor_and_above():
    assert bootstrap.check_python((3, 12, 0, "final", 0)) == (True, "python_ok:3.12")
    assert bootstrap.check_python((3, 14, 1, "final", 0))[0] is True


def test_bootstrap_stops_at_python_step_when_too_old(root):
    runner = FakeRunner()
    report = bootstrap.bootstrap(root, run=runner, opener=_refusing_opener,
                                 version_info=(3, 11, 0, "final", 0))
    assert report["ok"] is False
    assert report["reason"] == "python_too_old:3.11<3.12"
    assert report["steps"] == [{"step": "python", "ok": False, "reason": "python_too_old:3.11<3.12"}]
    assert runner.calls == []  # nothing ran — no venv, no pip


def test_bootstrap_source_is_parseable_by_an_old_grammar():
    """The floor refusal must be a message, not a SyntaxError: the file uses no syntax
    newer than Python 3.8 (checked by compiling it with feature_version=(3, 8))."""
    src = (repo_root / "scripts" / "bootstrap.py").read_text(encoding="utf-8")
    import ast
    ast.parse(src, feature_version=(3, 8))


def test_bootstrap_imports_only_stdlib():
    import ast
    src = (repo_root / "scripts" / "bootstrap.py").read_text(encoding="utf-8")
    names = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    assert names <= set(sys.stdlib_module_names), names - set(sys.stdlib_module_names)


# ── venv ───────────────────────────────────────────────────────────
def test_ensure_venv_is_idempotent(root):
    runner = FakeRunner()
    py, created = bootstrap.ensure_venv(root, python="/usr/bin/python3", run=runner)
    assert created is True
    assert py == bootstrap.venv_python(root)
    assert runner.calls[0]["argv"] == ["/usr/bin/python3", "-m", "venv", str(root / ".venv")]

    py2, created2 = bootstrap.ensure_venv(root, python="/usr/bin/python3", run=runner)
    assert (py2, created2) == (py, False)
    # the second call only asks whether that Python starts, with nothing of the venv loaded
    assert [call["argv"][1:] for call in runner.calls[1:]] == [["-I", "-S", "-c", "pass"]]


@pytest.mark.parametrize("how", ["does not start", "is gone"])
def test_a_venv_whose_python_does_not_start_is_kept_aside_and_made_again(root, capsys, how):
    """H623 — running the installer again repairs it, as after an upgrade of the system's Python."""
    py, _ = bootstrap.ensure_venv(root, run=FakeRunner())
    (root / ".venv" / "mine.txt").write_text("mine", encoding="utf-8")
    runner = FakeRunner(python_rc=127)
    if how == "is gone":
        if os.name == "nt":
            pytest.skip("windows-lane os-posix-api: a venv holds a link to its Python only on POSIX")
        py.unlink()
        py.symlink_to(root / "no" / "python3.12")
    assert bootstrap.ensure_venv(root, run=runner) == (py, True)
    (aside,) = root.glob(".venv.damaged-*")
    assert (aside / "mine.txt").read_text(encoding="utf-8") == "mine" and py.is_file()
    assert how in capsys.readouterr().err
    # a Python that is gone is not asked, and nothing in the old venv ran otherwise
    assert [call["argv"][1:3] for call in runner.calls] == ([] if how == "is gone" else [["-I", "-S"]]) + [["-m", "venv"]]


def test_a_broken_venv_that_is_in_use_is_refused_by_name(root, monkeypatch):
    bootstrap.ensure_venv(root, run=FakeRunner())

    def held(*_args):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(bootstrap.os, "replace", held)
    with pytest.raises(bootstrap.BootstrapError) as ei:
        bootstrap.ensure_venv(root, run=FakeRunner(python_rc=1))
    assert ei.value.reason == "venv_in_use" and "stop Nerva" in ei.value.detail


def test_ensure_venv_names_the_failure(root):
    with pytest.raises(bootstrap.BootstrapError) as ei:
        bootstrap.ensure_venv(root, run=FakeRunner(venv_rc=1))
    assert ei.value.reason == "venv_create_failed"


# ── deps ───────────────────────────────────────────────────────────
def test_pip_install_uses_hash_pinned_lock_by_default(root):
    runner = FakeRunner()
    py, _ = bootstrap.ensure_venv(root, run=FakeRunner())
    argv = bootstrap.pip_install_locked(py, root, run=runner)
    assert "--require-hashes" in argv
    assert argv[-1].endswith("requirements-beta.lock")


def test_pip_install_unlocked_falls_back_to_txt_and_names_failure(root):
    runner = FakeRunner()
    py, _ = bootstrap.ensure_venv(root, run=FakeRunner())
    argv = bootstrap.pip_install_locked(py, root, unlocked=True, run=runner)
    assert "--require-hashes" not in argv
    assert argv[-1].endswith("requirements-beta.txt")

    with pytest.raises(bootstrap.BootstrapError) as ei:
        bootstrap.pip_install_locked(py, root, run=FakeRunner(pip_rc=2))
    assert ei.value.reason == "pip_install_failed"


def test_pip_install_refuses_missing_lock_without_explicit_unlocked_opt_in(root):
    py, _ = bootstrap.ensure_venv(root, run=FakeRunner())
    (root / bootstrap.LOCK_FILE).unlink()
    runner = FakeRunner()

    with pytest.raises(bootstrap.BootstrapError) as ei:
        bootstrap.pip_install_locked(py, root, run=runner)

    assert ei.value.reason == "requirements_missing"
    assert runner.calls == []


def test_explicit_unlocked_opt_in_still_uses_loose_file_when_lock_is_missing(root):
    py, _ = bootstrap.ensure_venv(root, run=FakeRunner())
    (root / bootstrap.LOCK_FILE).unlink()
    runner = FakeRunner()

    argv = bootstrap.pip_install_locked(py, root, unlocked=True, run=runner)

    assert argv[-1].endswith(bootstrap.LOOSE_REQUIREMENTS)
    assert "--require-hashes" not in argv
    assert len(runner.calls) == 1


@pytest.mark.parametrize("kind", ["directory", "dangling_symlink"])
def test_pip_install_refuses_nonfile_lock_without_downgrading(root, kind):
    py, _ = bootstrap.ensure_venv(root, run=FakeRunner())
    lock = root / bootstrap.LOCK_FILE
    lock.unlink()
    if kind == "directory":
        lock.mkdir()
    else:
        try:
            lock.symlink_to(root / "missing-target")
        except OSError as exc:
            if sys.platform == "win32" and getattr(exc, "winerror", None) == 1314:
                pytest.skip("Windows symlink privilege is unavailable")
            raise
    runner = FakeRunner()

    with pytest.raises(bootstrap.BootstrapError) as ei:
        bootstrap.pip_install_locked(py, root, run=runner)

    assert ei.value.reason == "requirements_lock_unreadable"
    assert runner.calls == []


def test_pip_install_names_lock_metadata_error_without_downgrading(root, monkeypatch):
    py, _ = bootstrap.ensure_venv(root, run=FakeRunner())
    lock = root / bootstrap.LOCK_FILE
    runner = FakeRunner()
    original = Path.is_file

    def inaccessible(path):
        if path == lock:
            raise PermissionError("modeled unreadable lock path")
        return original(path)

    monkeypatch.setattr(Path, "is_file", inaccessible)

    with pytest.raises(bootstrap.BootstrapError) as ei:
        bootstrap.pip_install_locked(py, root, run=runner)

    assert ei.value.reason == "requirements_lock_unreadable"
    assert runner.calls == []


# ── runtimes ───────────────────────────────────────────────────────
def test_detect_runtimes_reports_named_reasons_and_probes_only_loopback():
    class Resp:
        status = 200

        def close(self):
            pass

    seen = []

    def opener(url, timeout=None):
        seen.append(url)
        if "11434" in url:
            return Resp()
        raise urllib.error.URLError(ConnectionRefusedError(111, "refused"))

    rows = bootstrap.detect_runtimes(opener=opener)
    by = {r["name"]: r for r in rows}
    assert by["ollama"] == {"name": "ollama", "url": "http://127.0.0.1:11434/api/tags",
                            "reachable": True, "reason": "ok"}
    assert by["lm_studio"]["reachable"] is False
    assert by["lm_studio"]["reason"] == "connection_refused"
    assert all(u.startswith("http://127.0.0.1:") for u in seen)


def test_detect_runtimes_never_raises():
    def opener(url, timeout=None):
        raise TimeoutError("slow")

    rows = bootstrap.detect_runtimes(opener=opener)
    assert {r["reason"] for r in rows} == {"timeout"}

    def http_err(url, timeout=None):
        raise urllib.error.HTTPError(url, 503, "nope", {}, None)

    assert {r["reason"] for r in bootstrap.detect_runtimes(opener=http_err)} == {"http_status:503"}


def test_detect_gpu_is_report_only():
    assert bootstrap.detect_gpu(which=lambda _n: None, machine=lambda: "x86_64",
                                system=lambda: "Linux") == {
        "kind": "none_detected", "reason": "no_accelerator_tool_on_path"}
    assert bootstrap.detect_gpu(which=lambda n: "/usr/bin/nvidia-smi" if n == "nvidia-smi" else None,
                                machine=lambda: "x86_64", system=lambda: "Linux")["kind"] == "nvidia"
    assert bootstrap.detect_gpu(which=lambda _n: None, machine=lambda: "arm64",
                                system=lambda: "Darwin")["kind"] == "apple_silicon"


# ── smoke wiring ───────────────────────────────────────────────────
def test_run_install_smoke_wires_the_venv_and_parses_json(root):
    runner = FakeRunner(smoke_stdout="noise line\n" + json.dumps({"ok": True, "agents": 3}))
    venv_py = bootstrap.venv_python(root)
    payload = bootstrap.run_install_smoke(venv_py, root, run=runner,
                                          env={"ANTHROPIC_API_KEY": "sk-secret", "PATH": "/bin"})
    assert payload == {"ok": True, "agents": 3}
    call = runner.calls[0]
    assert call["argv"] == [str(venv_py), str(root / "scripts" / "install_smoke.py"), "--json"]
    assert call["cwd"] == str(root)
    # The child environment pins loopback and carries no cloud key.
    assert call["env"]["JARVIS_HOST"] == "127.0.0.1"
    assert "ANTHROPIC_API_KEY" not in call["env"]
    assert call["env"]["PATH"] == "/bin"


def test_run_install_smoke_names_failures(root):
    with pytest.raises(bootstrap.BootstrapError) as ei:
        bootstrap.run_install_smoke(Path("/v/bin/python"), root,
                                    run=FakeRunner(smoke_rc=1, smoke_stderr="Install smoke failed: boom\n"))
    assert ei.value.reason == "smoke_failed"
    assert "boom" in ei.value.detail

    with pytest.raises(bootstrap.BootstrapError) as ei:
        bootstrap.run_install_smoke(Path("/v/bin/python"), root,
                                    run=FakeRunner(smoke_stdout="not json at all"))
    assert ei.value.reason == "smoke_output_unparseable"


def test_subprocess_env_scrubs_every_cloud_key_and_pins_loopback():
    env = bootstrap.subprocess_env({
        "JARVIS_HOST": "0.0.0.0", "OPENAI_API_KEY": "x", "FOO_API_KEY": "y",
        "HOME": "/home/u", "JARVIS_USER_TOKEN": "keep-me",
    })
    assert env["JARVIS_HOST"] == "127.0.0.1"
    assert "OPENAI_API_KEY" not in env and "FOO_API_KEY" not in env
    assert env["HOME"] == "/home/u"
    assert env["JARVIS_USER_TOKEN"] == "keep-me"  # a *local* auth token is not a cloud key


# ── end to end (fakes) ─────────────────────────────────────────────
def test_bootstrap_happy_path_ends_inside_the_command_center(root, capsys):
    runner = FakeRunner()
    report = bootstrap.bootstrap(root, python="/usr/bin/python3", run=runner,
                                 opener=_refusing_opener, version_info=(3, 12, 4, "final", 0))
    assert report["ok"] is True
    assert [s["step"] for s in report["steps"]] == ["python", "venv", "deps", "clock", "runtimes", "smoke"]
    assert report["venv_created"] is True
    assert report["lock"] == "requirements-beta.lock"
    assert report["smoke"]["agents"] == 17
    assert report["next_step_url"] == "http://127.0.0.1:8080/v2"

    text = bootstrap.print_next_step(root=root, out=io.StringIO())
    assert "http://127.0.0.1:8080/v2" in text
    assert "doctor.py" in text
    assert "0.0.0.0" not in text
    # Nothing was written besides the venv: no .env, no config.
    assert sorted(p.name for p in root.iterdir()) == [
        ".venv", "requirements-beta.lock", "requirements-beta.txt", "scripts"]


def test_bootstrap_second_run_reuses_venv_and_still_smokes(root):
    runner = FakeRunner()
    first = bootstrap.bootstrap(root, run=runner, opener=_refusing_opener,
                                version_info=(3, 12, 0, "final", 0))
    second = bootstrap.bootstrap(root, run=runner, opener=_refusing_opener,
                                 version_info=(3, 12, 0, "final", 0))
    assert first["venv_created"] is True and second["venv_created"] is False
    venv_calls = [c for c in runner.calls if c["argv"][1:3] == ["-m", "venv"]]
    assert len(venv_calls) == 1
    assert second["ok"] is True


def test_bootstrap_reports_smoke_failure_not_success(root):
    report = bootstrap.bootstrap(root, run=FakeRunner(smoke_rc=1, smoke_stderr="x: readyz 503"),
                                 opener=_refusing_opener, version_info=(3, 12, 0, "final", 0))
    assert report["ok"] is False
    assert report["steps"][-1] == {"step": "smoke", "ok": False, "reason": "smoke_failed"}


_original_bootstrap = bootstrap.bootstrap


def test_bootstrap_never_emits_a_non_loopback_bind(root, capsys, monkeypatch):
    """Whatever the operator's shell says, the bootstrap output and the environment it
    hands to children never carry 0.0.0.0 — the only bind it knows is 127.0.0.1."""
    monkeypatch.setenv("JARVIS_HOST", "0.0.0.0")
    runner = FakeRunner()
    monkeypatch.setattr(bootstrap, "bootstrap",
                        lambda root_, **kw: _original_bootstrap(
                            root_, run=runner, opener=_refusing_opener,
                            version_info=(3, 12, 0, "final", 0), **kw))
    rc = bootstrap.main(["--root", str(root)])
    out = capsys.readouterr()
    assert rc == 0
    assert "0.0.0.0" not in out.out + out.err
    smoke_envs = [c["env"] for c in runner.calls if c.get("env") is not None]
    assert smoke_envs and all(e["JARVIS_HOST"] == "127.0.0.1" for e in smoke_envs)
    src = (repo_root / "scripts" / "bootstrap.py").read_text(encoding="utf-8")
    assert "0.0.0.0" not in src


def test_main_json_and_exit_code(root, capsys, monkeypatch):
    monkeypatch.setattr(bootstrap, "bootstrap",
                        lambda root_, **kw: _original_bootstrap(
                            root_, run=FakeRunner(), opener=_refusing_opener,
                            version_info=(3, 11, 0, "final", 0), **kw))
    rc = bootstrap.main(["--root", str(root), "--json"])
    out = capsys.readouterr()
    assert rc == 1
    payload = json.loads(out.out)
    assert payload["ok"] is False and payload["reason"].startswith("python_too_old")
    assert "Install Python 3.12+" in out.err


def test_wrappers_delegate_to_bootstrap():
    """install.sh / INSTALL.bat are thin: they hand over to scripts/bootstrap.py and
    never run the full pytest suite as part of an install."""
    sh = (repo_root / "install.sh").read_text(encoding="utf-8")
    bat = (repo_root / "INSTALL.bat").read_text(encoding="utf-8")
    assert "scripts/bootstrap.py" in sh
    assert "set -euo pipefail" in sh
    assert "scripts\\bootstrap.py" in bat
    assert "-m pytest" not in bat
    assert "0.0.0.0" not in sh and "0.0.0.0" not in bat


def test_real_interpreter_runs_the_floor_check():
    """The one real subprocess: the running interpreter must pass its own floor."""
    proc = subprocess.run(
        [sys.executable, "-c",
         f"import sys; sys.path.insert(0, {str(repo_root)!r}); from scripts import bootstrap; "
         "ok, r = bootstrap.check_python(); print(r); raise SystemExit(0 if ok else 3)"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.startswith("python_ok:")


def test_cli_json_reports_named_lock_refusal_and_failure_status(root, monkeypatch, capsys):
    (root / bootstrap.LOCK_FILE).unlink()
    bootstrap.ensure_venv(root, run=FakeRunner())
    original = bootstrap.bootstrap

    def run(root_, **kwargs):
        return original(root_, **kwargs, run=lambda argv, **k: FakeProc(0) if argv[1] == "-I" else pytest.fail("pip reached"),
                        opener=lambda *a, **k: pytest.fail("network reached"))

    monkeypatch.setattr(bootstrap, "bootstrap", run)
    assert bootstrap.main(["--root", str(root), "--json"]) == 1
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["ok"] is False
    assert report["steps"][-1]["step"] == "deps"
    assert report["steps"][-1]["ok"] is False
    assert report["reason"].startswith("requirements_missing:")
    assert bootstrap.LOCK_FILE in report["reason"]
    assert report["runtimes"] == [] and report["smoke"] == {}


# ── --partner: the stricter settings of a design-partner install (GAP-0) ──────────
_REPO_ENV = repo_root / ".env"


class PartnerInstall:
    """The installer people run over a throwaway checkout and a fresh data folder. Its network
    steps are faked; the clock and the partner step are the real scripts in their own process,
    in a terminal where a person can answer (Windows has none here: ``--grants`` answers)."""

    def __init__(self, tmp: Path):
        self.root, self.home, self.output = tmp / "checkout", tmp / "nerva-data", ""
        (self.root / "scripts").mkdir(parents=True)
        (self.root / "requirements-beta.lock").write_text("fastapi==1\n", encoding="utf-8")
        for name in ("install_smoke.py", "start_activation_clock.py", "partner_settings.py"):
            (self.root / "scripts" / name).write_text("# the checkout's own copy\n", encoding="utf-8")
        self.env = {name: value for name, value in os.environ.items()
                    if not name.startswith(("JARVIS_", "NERVA_"))}
        (tmp / "os-home").mkdir()
        self.env.update(JARVIS_USER_HOME=str(self.home), JARVIS_TESTING="1", JARVIS_LLM_WARMUP="0",
                        HOME=str(tmp / "os-home"), PYTHONUTF8="1")

    def install(self, *options: str, typed: str = "") -> int:
        fake, screen = FakeRunner(), self.root / "screen.txt"

        def run(argv, **kwargs):
            script = Path(str(argv[1])).name
            if script not in ("start_activation_clock.py", "partner_settings.py"):
                return fake(argv, **kwargs)
            assert argv[0] == str(bootstrap.venv_python(self.root))
            kwargs.update(cwd=str(repo_root), env=self.env)
            terminal = []
            if script == "partner_settings.py":
                kwargs["stderr"] = screen.open("wb")          # where a person reads the question
                kwargs["stdin"] = subprocess.DEVNULL
                if typed and os.name != "nt":
                    terminal = list(os.openpty())
                    os.write(terminal[0], typed.encode())
                    kwargs["stdin"] = terminal[1]
            try:
                proc = subprocess.run([sys.executable, str(repo_root / "scripts" / script), *argv[2:]], **kwargs)
            finally:
                for end in terminal:
                    os.close(end)
                if script == "partner_settings.py":
                    kwargs["stderr"].close()
            self.output += (proc.stdout or "") + (proc.stderr or "")
            return proc

        out, err = io.StringIO(), io.StringIO()
        with pytest.MonkeyPatch.context() as patch, redirect_stdout(out), redirect_stderr(err):
            patch.setattr(bootstrap, "bootstrap", lambda root_, **kw: _original_bootstrap(
                root_, run=run, opener=_refusing_opener, version_info=(3, 12, 0, "final", 0), **kw))
            status = bootstrap.main(["--root", str(self.root), *options])
        self.output += out.getvalue() + err.getvalue()
        if screen.exists():
            self.output += screen.read_text(encoding="utf-8")
        return status

    @property
    def key(self) -> str:
        line = next(line for line in (self.home / ".env").read_text(encoding="utf-8").splitlines()
                    if line.startswith("NERVA_AUDIT_KEY="))
        return line.partition("=")[2]

    def content(self) -> dict:
        """What the owner would miss or find changed: every plain file, every setting, every audit row."""
        found = {}
        for path in sorted(self.home.rglob("*")):
            if path.suffix == ".db":
                with closing(sqlite3.connect(path)) as conn:
                    found[path.name] = list(conn.iterdump())
            elif path.is_file() and not path.name.endswith((".db-wal", ".db-shm", ".lock")):
                found[str(path.relative_to(self.home))] = path.read_bytes()
        return found


@pytest.fixture(scope="module")
def partner(tmp_path_factory):
    """One partner install, asked at the terminal, and what it left behind."""
    if _REPO_ENV.exists():
        pytest.skip("this checkout has a .env of its own, which wins over the data folder's")
    made = PartnerInstall(tmp_path_factory.mktemp("partner"))
    options = ("--partner", "--grants", "social_x:veronica,writeback_github:stark") if os.name == "nt" else ("--partner",)
    # a wrong agent and a wrong plugin are asked again; a plugin can be named by its number
    made.number = list(partner_settings.held_back()).index("writeback_github") + 1    # grows with the catalogue
    made.status = made.install(*options, typed=f"nobody\nveronica\nsocial_z\nsocial_x\nStark\n{made.number}\n\n")
    return made


def test_partner_option_leaves_the_posture_and_a_key_nobody_was_shown(partner):
    assert partner.status == 0, partner.output
    settings = sqlite3.connect(partner.home / "memory" / "settings.db")
    with closing(settings):
        stored = {f"{category}.{key}": json.loads(value) for category, key, value in
                  settings.execute("SELECT category, key, value FROM settings")}
    assert stored["product.posture"] == "design_partner"
    assert stored["security.guardrails_mode"] == "REDACT"      # what the hardened default alone does not change
    env = (partner.home / ".env").read_text(encoding="utf-8")
    assert "\nNERVA_HARDENED=1 " in env and env.count("NERVA_HARDENED=1\n") == 0      # its own line, comment kept
    assert "NERVA_PLUGIN_GRANTS=social_x:veronica,writeback_github:stark\n" in env
    assert re.fullmatch(r"[0-9a-f]{64}", partner.key)
    assert partner.key not in partner.output
    assert "Keep a copy away from this computer" in partner.output
    if os.name != "nt":
        assert (partner.home / ".env").stat().st_mode & 0o777 == 0o600
        assert f"  {partner.number:>2}  writeback_github " in partner.output       # the number a person reads there
        assert "'nobody' is not an agent" in partner.output and "'social_z' is not a plugin" in partner.output
    for path in partner.home.rglob("*"):                        # and it is in no other file
        if path.is_file() and path.name != ".env":
            assert partner.key.encode() not in path.read_bytes(), path


def test_a_second_partner_run_changes_nothing(partner):
    before = partner.content()
    assert "settings.db" in before and "audit.db" in before
    partner.output = ""
    assert partner.install("--partner", typed="friday\n1\n\n") == 0      # not asked again: the answer stands
    assert "everything was in place, nothing was changed" in partner.output
    assert "Agents:" not in partner.output
    assert partner.content() == before


def test_a_hub_starts_with_the_partner_settings_and_reports_every_stricter_value(partner):
    with closing(socket.socket()) as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    log = partner.root / "hub.log"
    with log.open("wb") as out:
        hub = subprocess.Popen([sys.executable, str(repo_root / "serve.py")], cwd=str(repo_root),
                               env={**partner.env, "JARVIS_PORT": str(port)}, stdin=subprocess.DEVNULL,
                               stdout=out, stderr=subprocess.STDOUT)

    def ask(path):
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=30) as answer:
            return json.loads(answer.read())

    try:
        deadline = time.monotonic() + 120
        while True:
            try:
                ask("/readyz")
                break
            except (OSError, ValueError):
                assert hub.poll() is None, log.read_text(encoding="utf-8", errors="replace")[-3000:]
                assert time.monotonic() < deadline
                time.sleep(0.1)
        posture, plugins = ask("/api/security/posture"), ask("/plugins")
    finally:
        hub.terminate()
        hub.wait(30)
    assert posture["hardened"] == {
        "enabled": True, "guardrails_mode_default": "REDACT", "audit_key_required": True, "audit_key_present": True,
        "strict_egress_forced": True, "mutating_mcp_blocked": True, "plugin_least_privilege": True}
    assert posture["guardrails"]["mode"] == "REDACT"
    assert posture["product_posture"]["name"] == "design_partner"
    assert plugins["least_privilege"] is True
    grants = {row["id"]: row["grants"] for row in plugins["plugins"] if row["grants"]}
    assert grants == {"social_x": ["veronica"], "writeback_github": ["stark"]}
    assert partner.key not in log.read_text(encoding="utf-8", errors="replace")


def test_without_the_option_only_the_environment_and_the_clock_are_written(tmp_path):
    plain = PartnerInstall(tmp_path)
    plain.env["JARVIS_USER_HOME"], plain.env["JARVIS_HOME"] = "", str(plain.home)
    before = {path.relative_to(tmp_path) for path in tmp_path.rglob("*")}
    assert plain.install() == 0, plain.output
    new = {path.relative_to(tmp_path) for path in tmp_path.rglob("*")} - before
    assert {path for path in new if path.parts[:2] != ("checkout", ".venv")} == {
        Path("nerva-data"), *(Path("nerva-data") / name for name in ("activation.json", "install_id", "install_id.lock"))}
    assert "partner" not in plain.output


def test_a_partner_step_that_was_refused_is_no_successful_install(root, capsys, monkeypatch):
    (root / "scripts" / "partner_settings.py").write_text("# fake\n", encoding="utf-8")
    fake = FakeRunner()

    def run(argv, **kwargs):
        if argv[1].endswith("partner_settings.py"):
            assert argv[2:] == ["--grants=none"] and kwargs["cwd"] == str(root)
            assert "timeout" not in kwargs and "env" not in kwargs, "it waits for a person, in their environment"
            return FakeProc(1, stdout='{"ok": false, "reason": "process_env", "detail": "why"}\n')
        return fake(argv, **kwargs)

    monkeypatch.setattr(bootstrap, "bootstrap", lambda root_, **kw: _original_bootstrap(
        root_, run=run, opener=_refusing_opener, version_info=(3, 12, 0, "final", 0), **kw))
    assert bootstrap.main(["--root", str(root), "--partner", "--grants", "none", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False and report["reason"] == "partner_process_env: why"
    assert report["steps"][-1] == {"step": "partner", "ok": False, "reason": "partner_process_env"}
    assert not any(call["argv"][1].endswith("install_smoke.py") for call in fake.calls)


def test_grants_without_partner_is_a_usage_error(root, capsys):
    with pytest.raises(SystemExit) as stopped:
        bootstrap.main(["--root", str(root), "--grants", "none"])
    assert stopped.value.code == 2 and "--grants needs --partner" in capsys.readouterr().err


def test_every_wrapper_passes_the_partner_option_on():
    ps1 = (repo_root / "install.ps1").read_text(encoding="utf-8")
    assert '$arguments += "--partner"' in ps1 and '"--grants=$Grants"' in ps1
    for name in ("install.sh", "INSTALL.bat"):      # these forward what they do not know
        text = (repo_root / name).read_text(encoding="utf-8")
        assert "--partner" in text and "FORWARD" in text


def test_h001_bootstrap_installs_runnable_nerva_console_entrypoint(tmp_path):
    """H001 acceptance (part 1): install a console entry point inside .venv and execute it."""
    fake_root = tmp_path / "checkout"
    fake_root.mkdir()
    runner = FakeRunner()
    py, created = bootstrap.ensure_venv(fake_root, run=runner)
    assert created is True and py.is_file()
    entry = bootstrap.venv_nerva(fake_root)
    assert entry.is_file()

    # Point a real wrapper in tmp_path at the running Python interpreter + real repo_root,
    # and run the installed `nerva` console script from an unrelated working directory.
    live_root = tmp_path / "live"
    scripts_dir = live_root / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    scripts_dir.mkdir(parents=True)
    if os.name == "nt":
        cmd = scripts_dir / "nerva.cmd"
        cmd.write_text(
            "@echo off\n"
            f"set \"PYTHONPATH={repo_root}\"\n"
            f"\"{sys.executable}\" -m agents.cli.nerva %*\n"
            "exit /b %ERRORLEVEL%\n",
            encoding="utf-8",
            newline="\n",
        )
        invoke = ["cmd.exe", "/c", str(cmd), "--help"]
    else:
        sh_path = scripts_dir / "nerva"
        sh_path.write_text(
            "#!/bin/sh\n"
            f"export PYTHONPATH={repo_root!s}\n"
            f"exec {sys.executable!r} -m agents.cli.nerva \"$@\"\n",
            encoding="utf-8",
            newline="\n",
        )
        os.chmod(sh_path, 0o700)
        invoke = [str(sh_path), "--help"]
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    generated = entry.read_text(encoding="utf-8")
    assert "-m agents.cli.nerva" in generated and str(fake_root.resolve()) in generated
    env = {**os.environ, "JARVIS_HOME": str(tmp_path / "clean-home"), "PYTHONUTF8": "1"}
    proc = subprocess.run(invoke, cwd=str(outside), env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "usage: nerva" in proc.stdout and "completion" in proc.stdout
