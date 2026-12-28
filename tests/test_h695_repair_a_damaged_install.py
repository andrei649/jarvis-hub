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
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import exec_cache
from scripts import bootstrap, doctor, update_repair
from tests.test_h624_update_apply import _env, _packages, _run, _wheel

REPO = Path(__file__).resolve().parents[1]
#: Nerva's own code that the update, the repair and the start guard run.
CODE = ("agents/*.py", "agents/_system/agents.yaml", "agents/cli/*.py", "agents/core/**/*.py",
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
    if "USERPROFILE" in env:                 # where pip on Windows looks for the owner's pip.ini
        env["USERPROFILE"] = env["HOME"]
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
    # What encrypts the backup comes from the environment the tests run in, not from the small lock. Nothing
    # else does: to this install every other package Nerva pins is one that an update left missing.
    import cryptography

    encrypts, here = tmp / "encrypts", Path(cryptography.__file__).parents[1]
    shutil.copytree(here / "cryptography", encrypts / "cryptography", ignore=shutil.ignore_patterns("__pycache__"))
    for found in here.glob("_cffi_backend*"):
        shutil.copyfile(found, encrypts / found.name)
    (site / "tests.pth").write_text(str(encrypts), encoding="utf-8")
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
    (b.work / ".env").unlink(missing_ok=True)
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


def _receipts(i) -> list[dict]:
    return [json.loads(line) for line in (i.data / "update/receipts.jsonl").read_text(encoding="utf-8").splitlines()]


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
    wrote: list[str] = []
    reader = threading.Thread(target=lambda: wrote.append(proc.stdout.read()), daemon=True)
    reader.start()                                # an unread pipe (4 KB on Windows) would stop the updater
    until, record = time.monotonic() + 120, None
    while proc.poll() is None and time.monotonic() < until:
        record = _record(i)
        if record and record.get("phase") == "fast_forwarded" and record.get("helper"):
            break
        time.sleep(0.005)
    if proc.poll() is not None or not (record and record.get("helper")):
        proc.kill()
        reader.join(30)
        raise AssertionError(f"the updater was not caught while it installs packages: {record}\n{''.join(wrote)}")
    _kill(record["runner"])                       # the updater, then the pip it had started
    if exec_cache._pid_alive(record["helper"]["pid"], record["helper"]["start"]):
        _kill(record["helper"])
    proc.wait(timeout=60)
    reader.join(60)
    said = "".join(wrote)
    assert proc.returncode != 0 and "installing" not in said.splitlines()[-1]
    assert _run(i.work, "rev-parse", "HEAD", env=i.env) == i.second

    code, said = i.run("scripts/update_repair.py", "--check")        # it names the step and changes nothing
    assert code == 1 and "DAMAGED update" in said and "cut off while installing packages" in said, said
    assert _run(i.work, "rev-parse", "HEAD", env=i.env) == i.second
    row = doctor.check_unfinished_update(i.work, {"JARVIS_HOME": str(i.data)})
    assert row.status == doctor.FAIL and "cut off while installing packages" in row.detail

    # one more run of UPDATE.bat: back to version one first, with everything whole, and then the update
    code, said = i.run("scripts/update_repair.py", "--update", "--stash")
    assert "cut off while installing packages: rolled back" in said and "nothing is damaged" in said, said
    back = next(row for row in _receipts(i) if row.get("result"))
    assert back["result"] == "rolled_back" and back["interrupted_at"] == "installing packages"
    assert back["stash_restored"] is True and back["dependencies_restored"] is True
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
        # the owner's settings; what reads this file is one of the packages this install has lost
        (i.work / ".env").write_text("OLLAMA_HOST=http://127.0.0.1:11434\n", encoding="utf-8")
        installer = i.work / "scripts/bootstrap.py"
        installer.write_bytes(installer.read_bytes()[:3000])
        shutil.rmtree(next(i.site.glob("nerva_base-*.dist-info")))
        (i.site / "nerva_base.py").unlink()
        (i.site / "nerva_kept.py").unlink()
        code, said = i.run("scripts/update_repair.py")
        assert code == 0 and "cut off while writing the new files" in said, said
        assert "missing or cut short: scripts/bootstrap.py" in said, said
        assert "nerva-base (missing), nerva-kept (damaged)" in said and "nothing is damaged" in said, said
        assert _record(i) is None and _receipts(i)[-1]["result"] == "rolled_back"
    assert not (i.work / "agents/core/brand_new.py").exists()
    _as_version_one(i)


def test_the_next_start_puts_back_the_packages_pip_was_cut_off_in(install):
    """The start has the packages of no version: neither what Nerva goes out with nor what reads its ``.env``."""
    i = install
    _run(i.work, "fetch", "-q", env=i.env)
    _run(i.work, "checkout", "-q", "README.md", env=i.env)
    _run(i.work, "merge", "-q", "--ff-only", i.second, env=i.env)
    shutil.rmtree(next(i.site.glob("nerva_base-*.dist-info")))
    (i.site / "nerva_kept.py").unlink()
    (i.data / "update").mkdir()
    (i.data / "update/current.json").write_text(json.dumps({
        "id": "r2", "kind": "update", "phase": "fast_forwarded", "from": i.first, "to": i.second, "branch": "main",
        "merge_started": True, "dependencies_changed": True, "migrations": True, "boots": 0,
        "started_at": time.time()}), encoding="utf-8")
    ran = subprocess.run([str(i.python), str(i.work / "serve.py")], cwd=i.work, capture_output=True, text=True,
                         env={**i.env, "JARVIS_HOME": str(i.data), "JARVIS_CONTAINER": "none"}, timeout=120)
    record = _record(i)
    assert record["phase"] == "rolled_back_restarting" and record["dependencies_restored"] is True, (record, ran.stderr)
    assert ran.returncode == 1                    # the previous code started, and this small install has no web server
    (i.work / "README.md").write_text("Nerva\nmy own line\n", encoding="utf-8")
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
    monkeypatch.setattr(hub_update_apply, "lock_path", lambda: tmp_path / "checkout.lock")   # not this checkout's own
    monkeypatch.setattr(hub_update_repair, "diagnose", lambda: {"ok": True, "parts": []})
    monkeypatch.setattr(hub_update_repair, "_fetch", lambda say: pytest.fail("the network was asked"))
    hub_update_apply._trust_path().parent.mkdir(parents=True)
    hub_update_apply._trust_path().write_text("{ half", encoding="utf-8")
    with pytest.raises(hub_update_apply.UpdateRefused, match="trust_unreadable"):
        hub_update_repair.apply_offline(lambda line: None)
    monkeypatch.setattr(hub_update_apply, "_rev", lambda ref: "a" * 40)
    assert hub_update_apply._trusted_here({"to": "a" * 40})["trusted"] is False


def test_the_key_of_the_backup_is_read_once_the_package_that_reads_it_is_back(monkeypatch):
    """The new version had run on the data, so going back restores it, and the key is only in the ``.env`` file."""
    from agents.core import backup, env_provenance, hub_update_apply

    here: list[str] = []

    def load(*, refuse=True):
        if not here:
            raise ModuleNotFoundError("No module named 'dotenv'", name="dotenv")
        monkeypatch.setattr(env_provenance, "_HUB_LOADED", {})
        here.append("key read")

    monkeypatch.setattr(env_provenance, "_HUB_LOADED", None)
    monkeypatch.setattr(env_provenance, "load_hub_env", load)
    monkeypatch.setitem(hub_update_apply._KEYS, "unread", False)
    monkeypatch.setattr(backup, "stage_restore", lambda name, **_kw: here.append(f"{name} staged") or {"ok": True})
    hub_update_apply.load_keys()
    here.append("packages back")
    hub_update_apply._stage_data_restore({"backup": "before"}, here.append, "manual")
    assert here[:3] == ["packages back", "key read", "before staged"]


OWN, MACHINE = "http://me:pass-word@proxy.example:3128", "http://machine.example:8080"


@pytest.fixture
def ways(monkeypatch, tmp_path):
    """What pip and ``git fetch`` are started with while Nerva is being repaired: ``ways(file, gone, **set)``, with
    *file* the ``.env`` of the install and *gone* the modules that do not load."""
    from agents.core import env_provenance, hub_update, hub_update_apply

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    for name in hub_update._WAY_OUT:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.replace("JARVIS_", "NERVA_"), raising=False)
    monkeypatch.setattr(env_provenance, "_HUB_LOADED", None)
    monkeypatch.setattr(env_provenance, "REPO_ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(hub_update, "repo_root", lambda: tmp_path)
    (tmp_path / hub_update_apply.DEPENDENCY_LOCK).write_text(f"base==1.0 --hash=sha256:{'0' * 64}\n", encoding="utf-8")
    monkeypatch.setattr(hub_update_apply, "_pip_environment_ready", lambda log: True)
    # not the whole environment: a line of the update's log has a limit, and Windows has long lists of folders
    shows = ("import json, os; print('ENV', json.dumps({k: v for k, v in os.environ.items() "
             "if 'PROXY' in k.upper() or k.startswith(('GIT_', 'PIP_')) or 'pass' '-word' in v}))")
    monkeypatch.setattr(hub_update_apply, "_pip_argv", lambda lock: [sys.executable, "-c", shows, "install", str(lock)])
    monkeypatch.setattr(hub_update, "_git_argv", lambda *args: [sys.executable, "-c", shows, *args])

    def ways(file, gone=(), **given):
        if file is not None:
            (tmp_path / ".env").write_text(file, encoding="utf-8")
        for name in gone:
            monkeypatch.setitem(sys.modules, name, None)
            parent, _, child = name.rpartition(".")
            if parent and parent in sys.modules:
                monkeypatch.delattr(sys.modules[parent], child, raising=False)
        for name, value in given.items():
            monkeypatch.setenv(name, value)
        said: list[str] = []
        went = hub_update_apply.install_dependencies(said.append)
        fetched = hub_update._git("fetch", "origin")
        names = {*hub_update._WAY_OUT, *hub_update._EVERY_PROGRAM} - {*given}
        assert not names & {*os.environ}                                       # the start after reads them itself
        shown = [json.loads(line[4:]) for line in (*said, fetched[1]) if line.startswith("ENV ")]
        return went, shown, "\n".join((*said, fetched[2])), json.loads(hub_update._git("status")[1][4:])

    return ways


DOOR, READER = "agents.core.security.program_door", "dotenv.parser"


@pytest.mark.parametrize("gone", [(), (READER,)], ids=["whole", "what reads .env is gone"])
@pytest.mark.parametrize("name", ["NERVA_PROXY", "HTTPS_PROXY", "all_proxy"])
def test_a_repair_goes_out_through_the_proxy_that_only_the_env_file_names(ways, gone, name):
    went, shown, said, _status = ways(f'export {name}="{OWN}"\n', gone)
    assert went and len(shown) == 2, said
    for env in shown:
        assert env["HTTPS_PROXY"].startswith("http://nerva:") and "@127.0.0.1:" in env["HTTPS_PROXY"]
        assert "pass-word" not in json.dumps(env)


@pytest.mark.parametrize("gone", [(DOOR,), (DOOR, READER)], ids=["the way out is gone", "what reads .env too"])
def test_a_repair_that_cannot_use_the_proxy_says_what_to_do_and_goes_round_nothing(ways, gone):
    went, shown, said, status = ways(f"NERVA_PROXY=\nNERVA_PROXY={OWN}  # the office\n", gone, HTTPS_PROXY=MACHINE,
                                    TELEGRAM_PROXY="http://t:pass-word@other.example:1")
    assert not went and shown == [] and "pass-word" not in said
    assert "NERVA_PROXY names a proxy" in said and "set HTTPS_PROXY to that address" in said and "--ignore-installed" in said
    assert "HTTPS_PROXY" not in status and status["GIT_ALLOW_PROTOCOL"] == "none"      # git still puts files right


@pytest.mark.parametrize("gone", [(DOOR,), (DOOR, READER)], ids=["the way out is gone", "what reads .env too"])
def test_a_proxy_for_every_program_that_only_the_env_file_names_is_not_gone_round(ways, gone):
    went, shown, said, _status = ways(f"HTTPS_PROXY={OWN}\n", gone)
    assert not went and shown == [] and "pass-word" not in said and ".env" in said


@pytest.mark.parametrize("gone", [(), (READER,), (DOOR, READER)], ids=["whole", "what reads .env is gone", "both gone"])
def test_an_env_file_that_names_two_proxies_does_not_count_as_none(ways, gone):
    went, shown, said, _status = ways(f"NERVA_PROXY={OWN}\nJARVIS_PROXY={MACHINE}\n", gone)
    assert not went and shown == [] and "pass-word" not in said
    assert "sets NERVA_PROXY and JARVIS_PROXY to different values" in said


@pytest.mark.parametrize("file, given, expected", [
    (None, {"TELEGRAM_PROXY": OWN}, None), (None, {"HTTPS_PROXY": MACHINE}, MACHINE),
    ("NERVA_PROXY=direct\n", {"HTTPS_PROXY": MACHINE}, None)], ids=["none declared", "the computer's", "direct"])
def test_a_repair_without_its_own_way_out_goes_as_every_program_of_the_computer_does(ways, file, given, expected):
    went, shown, said, status = ways(file, (DOOR,), **given)
    assert went and len(shown) == 2, said
    for env in shown:
        assert env.get("https_proxy", env.get("HTTPS_PROXY")) == expected
        assert "GIT_ALLOW_PROTOCOL" not in env and "pass-word" not in json.dumps(env) and (env.get("NO_PROXY") == "*") is (file is not None)
    assert "https_proxy" not in {name.lower() for name in status}


def test_the_stand_alone_repair_never_lets_git_onto_the_network(tmp_path):
    code, _out, said = update_repair.run_git(tmp_path, "ls-remote", "http://127.0.0.1:9/x.git")
    assert code != 0 and "transport 'http' not allowed" in said


def test_an_env_file_that_cannot_be_read_does_not_count_as_no_proxy(ways, tmp_path):
    (tmp_path / ".env").mkdir()
    went, shown, said, _status = ways(None)
    assert not went and shown == [] and "cannot be read here" in said and "NERVA_PROXY=direct for none" in said


def test_the_certificates_of_the_owner_reach_pip_while_certifi_is_gone(ways, tmp_path, monkeypatch):
    import certifi

    public = certifi.where()
    carried = SimpleNamespace(where=lambda: public)              # pip's own copy; the tests may run without pip
    for name in ("pip", "pip._vendor"):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(certifi=carried))

    own = tmp_path / "company.pem"
    own.write_text(Path(public).read_text(encoding="utf-8").split("-----END CERTIFICATE-----")[0]
                   + "-----END CERTIFICATE-----\n# of the owner\n", encoding="utf-8")
    _went, shown, said, _status = ways(f"NERVA_CA_BUNDLE={own}\n", (DOOR, "certifi"))
    assert len(shown) == 2, said
    whole = Path(shown[0]["PIP_CERT"]).read_text(encoding="utf-8")
    assert "# of the owner" in whole and whole.count("BEGIN CERTIFICATE") > 50
    assert shown[1]["GIT_SSL_CAINFO"] == shown[0]["PIP_CERT"]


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
