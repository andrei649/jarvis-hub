"""H695 — an update killed while it runs, and a package that is gone, on a real small install.

The programs a person runs, each in its own process: what ``UPDATE.bat`` starts
(``scripts/update_repair.py``), ``nerva update repair`` and ``serve.py``, in a git checkout that holds
Nerva's own update code, with a real ``.venv`` made by the installer from a lock, a package index in
a local folder and no network. The same file runs on Windows in
``.github/workflows/h695-update-native.yml``; nothing here is specific to one system.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import exec_cache
from scripts import bootstrap, doctor, update_repair
from tests.test_h624_update_apply import _env, _packages, _run, _wheel

REPO = Path(__file__).resolve().parents[1]
#: Nerva's own code that the update, the repair and the start guard run.
CODE = ("agents/*.py", "agents/_system/agents.yaml", "agents/cli/*.py", "agents/core/*.py",
        *(f"agents/core/{name}/**/*.py" for name in ("autonomy", "extensions", "kanban", "persistence", "security", "skills")),
        "scripts/nerva.py", "scripts/bootstrap.py", "scripts/update_repair.py", "scripts/venv_ownership.py",
        "scripts/__init__.py", "scripts/doctor.py", "serve.py", ".gitignore", ".gitattributes")
#: Stands for the start check of the new version (scripts/install_smoke.py boots the whole hub).
SMOKE = 'import os, sys\nsys.exit("the data folder is the real one") if "data" in os.path.basename(' \
        'os.environ["JARVIS_HOME"]) else print(\'{"ok": true}\')\n'
KEPT = {"settings.txt": "my settings\n", "queue.txt": "one job waits\n"}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """The install as version 1, with version 2 published."""
    tmp = tmp_path_factory.mktemp("install")
    env = _env(tmp / "home")
    (tmp / "home").mkdir()
    registry = tmp / "simple"
    base_1, base_2 = (_wheel(registry, "nerva-base", v, "nerva_base") for v in ("1.0", "2.0"))
    kept = _wheel(registry, "nerva-kept", "3.0", "nerva_kept")
    origin, work, upstream = tmp / "origin.git", tmp / "my install", tmp / "upstream"
    _run(tmp, "init", "-q", "--bare", "-b", "main", str(origin), env=env)
    _run(tmp, "clone", "-q", str(origin), str(upstream), env=env)
    for pattern in CODE:
        for found in REPO.glob(pattern):
            target = upstream / found.relative_to(REPO)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(found, target)

    def publish(version, lock, **files):
        init = (REPO / "agents/__init__.py").read_text(encoding="utf-8")
        old = next(line for line in init.splitlines() if line.startswith("__version__"))
        files["agents/__init__.py"] = init.replace(old, f'__version__ = "{version}"')
        for name, text in {**files, "requirements-beta.lock": lock}.items():
            (upstream / name).write_text(text, encoding="utf-8", newline="\n")
        _run(upstream, "add", "-A", env=env)
        _run(upstream, "commit", "-q", "-m", f"release {version}", env=env)
        _run(upstream, "push", "-q", "origin", "HEAD:main", env=env)
        return _run(upstream, "rev-parse", "HEAD", env=env)

    first = publish("1.0.0", base_1 + kept, **{"README.md": "Nerva\n", "scripts/install_smoke.py": SMOKE})
    _run(tmp, "clone", "-q", str(origin), str(work), env=env)
    updater = (REPO / "agents/core/hub_update_apply.py").read_text(encoding="utf-8")
    second = publish("1.1.0", base_2 + kept, **{
        "agents/core/hub_update_apply.py": "# version two\n" + updater, "agents/core/brand_new.py": "NEW = 1\n" * 50})
    with pytest.MonkeyPatch.context() as patched:
        patched.setenv("PIP_INDEX_URL", registry.as_uri())
        assert bootstrap.main(["--root", str(work), "--skip-smoke", "--json"]) == 0
    venv = work / ".venv"
    (venv / ("pip.ini" if os.name == "nt" else "pip.conf")).write_text(
        f"[global]\nindex-url = {registry.as_uri()}\n", encoding="utf-8")
    site = next(path for path in venv.rglob("site-packages"))
    # what encrypts the backup comes from the environment the tests run in, not from the small lock
    import cryptography

    (site / "tests.pth").write_text(str(Path(cryptography.__file__).parents[1]), encoding="utf-8")
    shutil.copytree(site, tmp / "site as installed")
    return SimpleNamespace(tmp=tmp, env=env, work=work, upstream=upstream, first=first, second=second, venv=venv,
                           site=site)


@pytest.fixture
def install(built):
    """The install as it was after installing, with data, an owner's edit and an untracked file."""
    b, data = built, built.tmp / "data"
    (b.work / ".git/index.lock").unlink(missing_ok=True)
    for args in (("reset", "-q", "--hard", b.first), ("clean", "-fdq"), ("stash", "clear")):
        _run(b.work, *args, env=b.env)
    shutil.rmtree(b.site)
    shutil.copytree(b.tmp / "site as installed", b.site)
    shutil.rmtree(data, ignore_errors=True)
    data.mkdir()
    for name, text in KEPT.items():
        (data / name).write_text(text, encoding="utf-8")
    (b.work / "README.md").write_text("Nerva\nmy own line\n", encoding="utf-8")
    (b.work / "notes.txt").write_text("my notes\n", encoding="utf-8")
    environ = {**b.env, "JARVIS_HOME": str(data), "JARVIS_CONTAINER": "none", "PYTHONUTF8": "1"}

    def start(script, *args):
        return subprocess.Popen([sys.executable, str(b.work / script), *args], cwd=b.tmp, env=environ,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8")

    def run(script, *args):
        proc = start(script, *args)
        said, _ = proc.communicate(timeout=180)
        return proc.returncode, said

    return SimpleNamespace(**vars(b), data=data, start=start, run=run, python=bootstrap.venv_python(b.work))


def _record(i) -> dict | None:
    try:
        return json.loads((i.data / "update" / "current.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _receipt(i) -> dict:
    return json.loads((i.data / "update" / "receipts.jsonl").read_text(encoding="utf-8").splitlines()[-1])


def _kill(mark: dict) -> None:
    os.kill(mark["pid"], getattr(signal, "SIGKILL", signal.SIGTERM))    # Windows: ends it at once too


def _nothing_of_the_owner_is_lost(i) -> None:
    assert (i.work / "README.md").read_text(encoding="utf-8") == "Nerva\nmy own line\n"
    assert (i.work / "notes.txt").read_text(encoding="utf-8") == "my notes\n"
    assert {name: (i.data / name).read_text(encoding="utf-8") for name in KEPT} == KEPT


def _as_version_one(i) -> None:
    assert _run(i.work, "rev-parse", "HEAD", env=i.env) == i.first
    assert _run(i.work, "status", "--porcelain", env=i.env).split() == ["M", "README.md", "??", "notes.txt"]
    packages = _packages(i.venv)
    assert (packages["nerva-base"], packages["nerva-kept"]) == ("1.0", "3.0")
    assert subprocess.run([str(i.python), "-c", "import nerva_base as b, nerva_kept; print(b.VERSION)"],
                          capture_output=True, text=True, check=True).stdout.strip() == "1.0"
    _nothing_of_the_owner_is_lost(i)


def test_an_update_killed_while_it_installs_packages_is_named_and_repaired_and_then_goes_through(install):
    i = install
    proc = i.start("scripts/update_repair.py", "--update", "--stash")
    until = time.monotonic() + 120
    while proc.poll() is None and time.monotonic() < until:
        record = _record(i)
        if record and record.get("phase") == "fast_forwarded" and record.get("helper"):
            break
        time.sleep(0.005)
    assert proc.poll() is None, proc.communicate()[0]
    _kill(record["runner"])                       # the updater, then the pip it had started
    if exec_cache._pid_alive(record["helper"]["pid"], record["helper"]["start"]):
        _kill(record["helper"])
    said, _ = proc.communicate(timeout=60)
    assert proc.returncode != 0 and "installing" not in said.splitlines()[-1]
    assert _run(i.work, "rev-parse", "HEAD", env=i.env) == i.second

    code, said = i.run("scripts/update_repair.py", "--check")        # it names the step and changes nothing
    assert code == 1 and "DAMAGED update" in said and "cut off while installing packages" in said, said
    assert _run(i.work, "rev-parse", "HEAD", env=i.env) == i.second
    row = doctor.check_unfinished_update(i.work, {"JARVIS_HOME": str(i.data)})
    assert row.status == doctor.FAIL and "cut off while installing packages" in row.detail

    # it is put right first; then the owner's edit stops the update, because nobody said to set it aside
    code, said = i.run("scripts/update_repair.py", "--update")
    assert "nothing is damaged" in said and code == 1 and "README.md" in said and "--stash" in said, said
    _as_version_one(i)
    assert _record(i) is None and _receipt(i)["result"] == "rolled_back"
    assert _receipt(i)["interrupted_at"] == "installing packages"

    code, said = i.run("scripts/update_repair.py", "--update", "--stash")
    assert code == 0 and "updated to 1.1.0" in said and "git stash apply" in said, said
    assert _run(i.work, "rev-parse", "HEAD", env=i.env) == i.second and _packages(i.venv)["nerva-base"] == "2.0"
    assert _record(i)["phase"] == "restarting" and _record(i)["backup"]      # the next start verifies it
    _run(i.work, "stash", "apply", env=i.env)
    _nothing_of_the_owner_is_lost(i)


def _cut_short(i) -> None:
    """The computer went off while git wrote version two over version one, among its files the updater
    itself. Git's lock is still there, and since then other programs got the numbers of the updater and
    of its git (this test's own process stands for them)."""
    _run(i.work, "fetch", "-q", env=i.env)
    _run(i.work, "stash", "push", "--message", "nerva-update-r1", env=i.env)
    stash = _run(i.work, "rev-parse", "stash@{0}", env=i.env)
    path = i.work / "agents/core/hub_update_apply.py"
    path.write_bytes(b"# version two\n" + path.read_bytes()[:9000] + b"\ndef half(")
    whole = (i.upstream / "agents/core/hub_update_apply.py").read_bytes()
    path.write_bytes(whole[:whole.index(b"def _write_json(") + 14])
    (i.work / "agents/core/brand_new.py").write_text("NEW = 1\n" * 3, encoding="utf-8", newline="\n")
    from hashlib import sha256

    lock, then = i.work / ".git/index.lock", time.time() - 60
    lock.write_bytes(b"half an index")
    os.utime(lock, (then, then))
    reused = {"pid": os.getpid(), "start": "1", "at": then - 1}
    (i.data / "update").mkdir()
    (i.data / "update/current.json").write_text(json.dumps({
        "id": "r1", "kind": "update", "phase": "backed_up", "from": i.first, "to": i.second, "branch": "main",
        "runner": reused, "helper": reused, "merge_started": True, "stashing": True, "stash": stash,
        "stash_parent": i.first, "untracked": sha256(b"?? notes.txt").hexdigest(), "dependencies_changed": True,
        "migrations": True, "boots": 0, "started_at": time.time()}), encoding="utf-8")


@pytest.mark.parametrize("way", ["what UPDATE.bat runs", "the next start"])
def test_an_updater_that_is_itself_half_written_is_put_right(install, way):
    """With UPDATE.bat the installer's own file is cut short and the packages are damaged too: one is
    gone, one has lost a file and still reads as the right version."""
    i = install
    _cut_short(i)
    if way == "the next start":
        said = subprocess.run([str(i.python), str(i.work / "serve.py")], cwd=i.work, capture_output=True, text=True,
                              env={**i.env, "JARVIS_HOME": str(i.data), "JARVIS_CONTAINER": "none"}, timeout=120)
        assert "cut off while writing the new files" in said.stderr, said.stderr
        assert _record(i)["phase"] == "rolled_back_restarting"            # the hub that starts closes it
        assert not _record(i).get("data_restore_staged")                  # nothing new ran on the data
    else:
        code, said = i.run("scripts/update_repair.py", "--check")
        assert code == 1 and "update: cut off while writing the new files" in said, said
        assert (i.work / ".git/index.lock").exists() and _record(i)["phase"] == "backed_up"
        installer = i.work / "scripts/bootstrap.py"
        installer.write_bytes(installer.read_bytes()[:3000])
        shutil.rmtree(next(i.site.glob("nerva_base-*.dist-info")))
        (i.site / "nerva_base.py").unlink()
        (i.site / "nerva_kept.py").unlink()
        code, said = i.run("scripts/update_repair.py")
        assert code == 0 and "cut off while writing the new files" in said, said
        assert "missing or cut short: scripts/bootstrap.py" in said, said
        assert "nerva-base (missing), nerva-kept (damaged)" in said and "nothing is damaged" in said, said
        assert _record(i) is None and _receipt(i)["result"] == "rolled_back"
    assert not (i.work / "agents/core/brand_new.py").exists()
    _as_version_one(i)


def test_a_lock_the_update_did_not_make_is_named_and_left(install):
    i = install
    _cut_short(i)
    lock = i.work / ".git/index.lock"
    os.utime(lock, (time.time() - 9000, time.time() - 9000))
    try:
        code, said = i.run("scripts/update_repair.py")
        assert code == 1 and "index.lock" in said and "delete that file" in said, said
        assert lock.exists() and _record(i)["phase"] == "backed_up"
    finally:
        lock.unlink()


def test_an_environment_whose_python_and_pip_are_gone_is_made_again_and_kept_aside(install):
    i = install
    i.python.unlink()
    if os.name != "nt":
        for name in ("python3", f"python3.{sys.version_info[1]}"):
            (i.python.parent / name).unlink(missing_ok=True)
    try:
        conf = next(p for p in (i.venv / "pip.conf", i.venv / "pip.ini") if p.exists()).read_text(encoding="utf-8")
        home = Path(i.env["HOME"])
        for where in (home / ".config/pip/pip.conf", home / "pip/pip.ini", home / ".pip/pip.conf"):
            where.parent.mkdir(parents=True, exist_ok=True)              # the index for the new environment
            where.write_text(conf, encoding="utf-8")
        code, said = i.run("scripts/update_repair.py")
        assert code == 0 and "the Python in .venv does not start: kept as .venv.damaged-" in said, said
        aside = next(i.work.glob(".venv.damaged-*"))
        assert (next(aside.rglob("site-packages")) / "nerva_kept.py").exists()
        _as_version_one(i)
    finally:
        for aside in i.work.glob(".venv.damaged-*"):
            shutil.rmtree(i.venv, ignore_errors=True)
            os.replace(aside, i.venv)
        if not i.python.exists():
            subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(i.venv)], check=True)


def test_a_start_without_its_packages_names_the_step_and_the_way_out(tmp_path):
    """The real serve.py, in a Python that has none of the packages."""
    done = subprocess.run([sys.executable, "-S", str(REPO / "serve.py")], cwd=REPO, capture_output=True, text=True,
                          env={**_env(tmp_path), "JARVIS_HOME": str(tmp_path / "data")}, timeout=60)
    assert done.returncode == 1
    assert "Missing dependencies:" in done.stdout and "fastapi" in done.stdout
    assert "Damaged step: the packages" in done.stdout and "update_repair.py" in done.stdout
    assert "Traceback" not in done.stderr


def test_pinned_keys_that_cannot_be_read_never_count_as_none_pinned(tmp_path, monkeypatch):
    from agents.core import hub_update, hub_update_apply, hub_update_repair

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(hub_update, "_install_kind", lambda: "git")
    monkeypatch.setattr(hub_update_repair, "diagnose", lambda: {"ok": True, "parts": []})
    monkeypatch.setattr(hub_update_repair, "_fetch", lambda say: pytest.fail("the network was asked"))
    hub_update_apply._trust_path().parent.mkdir(parents=True)
    hub_update_apply._trust_path().write_text("{ half", encoding="utf-8")
    with pytest.raises(hub_update_apply.UpdateRefused, match="trust_unreadable"):
        hub_update_repair.apply_offline(lambda line: None)
    monkeypatch.setattr(hub_update_apply, "_rev", lambda ref: "a" * 40)
    assert hub_update_apply._trusted_here({"to": "a" * 40})["trusted"] is False


def test_a_git_that_does_not_start_is_replaced_by_another_of_this_computer(tmp_path):
    """Git for Windows leaves its launcher on the PATH when the program behind it is gone."""
    broken, whole = tmp_path / "Broken" / "cmd", tmp_path / "Program Files" / "Git" / "mingw64" / "bin"
    for folder in (broken, whole):
        folder.mkdir(parents=True)
        (folder / "git.exe").write_bytes(b"")
    environ = {"PATH": f"{broken};relative", "PROGRAMFILES": str(tmp_path / "Program Files")}
    asked: list[str] = []

    def answers(program):
        asked.append(program)
        return program == str(whole / "git.exe")

    assert update_repair.find_git(environ, windows=True, answers=answers) == str(whole / "git.exe")
    assert asked[:2] == ["git", str(broken / "git.exe")]
    assert update_repair.find_git(environ, windows=True, answers=lambda program: False) is None


def test_the_updater_goes_on_with_the_git_that_runs(monkeypatch):
    from agents.core import hub_update, hub_update_apply

    real = shutil.which("git")
    monkeypatch.setitem(hub_update._GIT_PROGRAM, "path", "git-that-is-gone")
    monkeypatch.setitem(hub_update._GIT_PROGRAM, "looked", "")
    monkeypatch.setattr(update_repair, "find_git", lambda *a, **k: real)
    assert hub_update_apply._git("--version")[1].startswith("git version")
    assert hub_update._GIT_PROGRAM["path"] == real
    assert hub_update._git("--version")[0] == 0


def test_update_bat_runs_the_repair_and_reads_no_line_after_it(tmp_path):
    """cmd reads a batch file while it runs it, and the update replaces this one."""
    text = (REPO / "UPDATE.bat").read_text(encoding="utf-8")
    code = [line for line in text.splitlines() if not line.startswith("REM")]
    last = code.index("(")
    assert any("scripts\\update_repair.py !HOW!" in line for line in code[last:])
    assert code[-1] == ")" and code[-2].strip() == "exit /b !RC!"
    assert "git pull" not in text and "goto" not in text
    # an empty program ends with 0 too, so it is its answer that counts
    asks = subprocess.run([sys.executable, str(REPO / "scripts/update_repair.py"), "--help"], capture_output=True, text=True)
    assert '--help 2>nul | findstr /C:"--files"' in text and "--files" in asks.stdout
    if os.name != "nt":
        return
    folder = tmp_path / "my install"
    (folder / "scripts").mkdir(parents=True)
    (folder / "UPDATE.bat").write_text(text, encoding="utf-8", newline="")
    (folder / "scripts/update_repair.py").write_text(
        "import pathlib, sys\nif '--help' in sys.argv: sys.exit(print('--files'))\n"
        "print('ASKED', *sys.argv[1:])\n"
        "pathlib.Path('UPDATE.bat').write_text('echo REPLACED\\n' * 400)\nsys.exit(3)\n", encoding="utf-8")
    for word, asked in (("", "ASKED --update"), ("stash", "ASKED --update --stash"), ("check", "ASKED --check"),
                        ("repair", "ASKED --files")):
        (folder / "UPDATE.bat").write_text(text, encoding="utf-8", newline="")
        ran = subprocess.run(["cmd", "/d", "/c", "UPDATE.bat", *filter(None, [word])], cwd=folder, text=True,
                             capture_output=True, stdin=subprocess.DEVNULL, timeout=60,
                             env={**os.environ, "PATH": f"{Path(sys.executable).parent};{os.environ['PATH']}"})
        assert ran.returncode == 3 and asked in ran.stdout.splitlines(), ran.stdout + ran.stderr
        assert "Not finished" in ran.stdout and "REPLACED" not in ran.stdout
    (folder / "UPDATE.bat").write_text(text, encoding="utf-8", newline="")
    (folder / "scripts/update_repair.py").write_bytes(b"")               # and no git checkout to take it from
    ran = subprocess.run(["cmd", "/d", "/c", "UPDATE.bat"], cwd=folder, text=True, capture_output=True,
                         stdin=subprocess.DEVNULL, timeout=60,
                         env={**os.environ, "PATH": f"{Path(sys.executable).parent};{os.environ['PATH']}"})
    assert ran.returncode == 1 and "[OK]" not in ran.stdout and "is damaged" in ran.stdout, ran.stdout + ran.stderr
