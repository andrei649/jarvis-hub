"""Put an install right after an update that was cut off or lost a part it needs (H624, H695).

``UPDATE.bat`` runs this file, and a person can: ``python scripts/update_repair.py`` repairs,
``--check`` only says what is damaged, ``--update`` repairs and then updates to the newest commit
of the branch this checkout follows. It works while the hub cannot start, so it uses the standard
library alone and imports no other module of Nerva when it loads: those may be the damaged part.

The parts, in the order they are needed:

* **git** (:func:`find_git`): the ``git`` on the PATH may be missing or start no more (on Windows
  its launcher outlives the program behind it). Another git of this computer is used then.
* **the checkout** (:func:`put_back`): git writes the files one by one, so an interrupted update
  leaves some of the old commit, some of the new one and some half written. Only what git itself
  wrote is replaced. A file that holds anything else is the owner's: it is kept and named.
* **the environment** (:func:`environment`): a ``.venv`` whose Python does not start is moved
  aside, never deleted, and made again; a missing pip is put back.
* **the packages** (:func:`package_problems`): compared with the pinned lock, file by file.

The last step belongs to ``agents/core/hub_update_repair.py`` (``nerva update repair``), which knows
the update's own record. The data root is not touched here.
"""

from __future__ import annotations

import argparse
import csv
import importlib.metadata
import importlib.util
import json
import logging
import os
import re
import stat
import subprocess  # nosec B404 - fixed argv, no shell
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path

logger = logging.getLogger("jarvis.update_repair")

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCK_FILE = "requirements-beta.lock"
CHUNK = 200
BOOTSTRAP = "scripts/bootstrap.py"
#: Only code the hub needs to start; a deleted document or a changed setting is the owner's.
CODE = ("agents", "scripts", "serve.py")
_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "USERPROFILE",
             "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "COMSPEC", "PATHEXT")


# ── git ────────────────────────────────────────────────────────────────────────

def _git_answers(program: str) -> bool:
    try:
        done = subprocess.run([program, "--version"], capture_output=True, text=True, timeout=20,  # nosec B603
                              stdin=subprocess.DEVNULL, check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and done.stdout.startswith("git version")


def git_places(environ=None, *, windows: bool | None = None) -> list[str]:
    """Every git of this computer that may run: each one on the PATH, then the places the
    installers use. Never one inside the checkout, and never a relative place."""
    env = os.environ if environ is None else environ
    windows = os.name == "nt" if windows is None else windows
    name = "git.exe" if windows else "git"
    folders = [Path(part.strip('"')) for part in str(env.get("PATH", "")).split(";" if windows else ":") if part]
    if windows:
        for key in ("PROGRAMFILES", "PROGRAMW6432", "PROGRAMFILES(X86)"):
            if base := env.get(key):
                folders += [Path(base) / "Git" / sub for sub in ("cmd", "bin", "mingw64/bin")]
        if base := env.get("LOCALAPPDATA"):
            folders += [Path(base) / "Programs" / "Git" / sub for sub in ("cmd", "bin", "mingw64/bin")]
    else:
        folders += [Path(p) for p in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin")]
    found: list[str] = []
    for folder in folders:
        path = folder / name
        if folder.is_absolute() and str(path) not in found and path.is_file() \
                and not path.resolve().is_relative_to(REPO_ROOT):
            found.append(str(path))
    return found


def find_git(environ=None, *, windows: bool | None = None,
             answers: Callable[[str], bool] | None = None) -> str | None:
    """``"git"`` when the one on the PATH runs, else the full path of another that does, else None."""
    answers = answers or _git_answers
    if answers("git"):
        return "git"
    return next((path for path in git_places(environ, windows=windows) if answers(path)), None)


def run_git(root: Path, *args: str, data: bytes | None = None, program: str = "git",
            timeout: float = 300) -> tuple[int, bytes, str]:
    """git in *root* with fixed options and a small environment: ``(code, output, error)``. It works
    on the files that are here: past the proxy the owner may have declared (H281) it asks no other computer."""
    env = {key: value for key in _ENV_KEEP if (value := os.environ.get(key))}
    env.update({"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_ALLOW_PROTOCOL": "none", "GIT_NO_LAZY_FETCH": "1"})
    argv = [program, "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "--no-pager",
            "--literal-pathspecs", *args]
    try:
        done = subprocess.run(argv, cwd=root, capture_output=True, timeout=timeout, env=env,  # nosec B603
                              check=False, **({"stdin": subprocess.DEVNULL} if data is None else {"input": data}))
    except subprocess.TimeoutExpired:
        return 124, b"", "git timed out"
    except OSError as exc:
        return 126, b"", type(exc).__name__
    return done.returncode, done.stdout, done.stderr.decode("utf-8", "replace").strip()


Git = Callable[..., tuple[int, bytes, str]]


def git_of(root: Path, program: str = "git") -> Git:
    return lambda *args, **kw: run_git(root, *args, program=program, **kw)


# ── the checkout ───────────────────────────────────────────────────────────────

def _blobs(git: Git, shas: Iterable[str]) -> dict[str, bytes]:
    wanted = sorted({sha for sha in shas if set(sha) != {"0"}})
    code, out, _err = git("cat-file", "--batch", data="".join(f"{sha}\n" for sha in wanted).encode())
    if code != 0:
        raise OSError("git could not read its own files")
    found, at = {}, 0
    for sha in wanted:
        end = out.index(b"\n", at)
        size = int(out[at:end].split()[-1])
        found[sha] = out[end + 1:end + 1 + size]
        at = end + 1 + size + 1
    return found


def _lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")   # git may write a text file with the line ends of Windows


def _on_disk(path: Path) -> bytes | None | bool:
    """What a path holds: its bytes, None when there is nothing, False when it is not a file."""
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        return False
    try:
        if stat.S_ISLNK(info.st_mode):
            return os.fsencode(os.readlink(path))
        return path.read_bytes() if stat.S_ISREG(info.st_mode) else False
    except OSError:
        return False


def _whole(have: bytes, blob: bytes | None) -> bool:
    return blob is not None and (have == blob or _lf(have) == _lf(blob))


def _begins(have: bytes, blob: bytes | None) -> bool:
    """Whether *have* is the beginning of *blob*: a file git was still writing. A power cut can leave
    zeros where the rest was going to be."""
    have = have.rstrip(b"\0")
    return blob is not None and (blob.startswith(have) or _lf(blob).startswith(_lf(have).removesuffix(b"\r")))


def _inside(root: Path, path: Path) -> bool:
    """No folder on the way to *path* leads out of the checkout."""
    try:
        return path.parent.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def _remove(root: Path, path: Path) -> None:
    try:
        path.unlink()
    except PermissionError:          # Windows: a read-only file
        path.chmod(stat.S_IWRITE)
        path.unlink()
    for folder in path.parents:
        if folder == root:
            return
        try:
            folder.rmdir()           # only an empty one goes, as git does it
        except OSError:
            return


def put_back(root: Path, base: str, other: str, git: Git | None = None) -> dict:
    """Return HEAD, the index and the files to *base* after git was cut off between *base* and
    *other* (either way round): ``{"ok", "restored", "removed", "kept", "problem"}``.

    A file is replaced only when nothing in it can be lost: it is missing, or it holds what one
    of the two commits has at that path, or the beginning of it. Everything else is ``kept`` as
    it is. Running it again, or after it was itself cut off, does the same."""
    root = Path(root)
    git = git or git_of(root)
    out: dict = {"ok": False, "restored": [], "removed": [], "kept": [], "problem": None}
    if not (_SHA.match(base) and _SHA.match(other)):
        out["problem"] = "the commits are not known"
        return out
    code, raw, err = git("diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-abbrev", base, other)
    if code != 0:
        out["problem"] = err[-200:] or "git could not compare the two commits"
        return out
    fields = raw.split(b"\0")
    rows = []
    for meta, name in zip(fields[::2], fields[1::2], strict=False):
        mode_a, mode_b, sha_a, sha_b, _status = meta.decode("ascii")[1:].split()
        if "160000" not in (mode_a, mode_b):
            rows.append((os.fsdecode(name), mode_a, mode_b, sha_a, sha_b))
    rows.sort(key=lambda row: set(row[3]) != {"0"})   # what goes makes room first: a folder where a file was
    code, _out, err = git("reset", "-q", base)
    if code != 0:
        out["problem"] = err[-200:] or "git reset failed"
        return out
    write: list[str] = []
    try:
        for start in range(0, len(rows), CHUNK):
            part = rows[start:start + CHUNK]
            blobs = _blobs(git, [sha for row in part for sha in row[3:]])
            for name, mode_a, mode_b, sha_a, sha_b in part:
                path, old, new = root / name, blobs.get(sha_a), blobs.get(sha_b)
                have = _on_disk(path)
                if have is None:
                    if old is not None:
                        write.append(name)
                elif have is False or not _inside(root, path):
                    out["kept"].append(name)
                elif _whole(have, old):
                    if mode_a != mode_b:
                        write.append(name)
                elif not (_whole(have, new) or _begins(have, new) or _begins(have, old)):
                    out["kept"].append(name)
                elif old is None:
                    _remove(root, path)
                    out["removed"].append(name)
                else:
                    write.append(name)
    except (OSError, ValueError) as exc:
        out["problem"] = f"a file could not be read or removed ({type(exc).__name__})"
        return out
    if write:
        code, _out, err = git("checkout", "-q", base, "--pathspec-from-file=-", "--pathspec-file-nul",
                              data=b"\0".join(os.fsencode(name) for name in write))
        if code != 0:
            out["problem"] = err[-200:] or "git checkout failed"
            return out
    out["restored"] = write
    out["ok"] = True
    return out


def damaged_code(root: Path, git: Git | None = None) -> tuple[list[str], list[str]]:
    """Python files of the hub that are not whole: ``(cut short, missing)``. A crash leaves a file
    empty or cut short, and nothing of the owner is in it. A missing one may have been deleted on
    purpose, so the caller decides. A file with any text of its own is an edit, never damage."""
    root = Path(root)
    git = git or git_of(root)
    code, raw, _err = git("diff", "--name-only", "-z", "--no-renames", "--diff-filter=MD", "--", *CODE)
    if code != 0:
        return [], []
    short, missing = [], []
    for name in (os.fsdecode(item) for item in raw.split(b"\0") if item):
        if not name.endswith(".py"):
            continue
        have = _on_disk(root / name)
        if have is None:
            missing.append(name)
        elif have is not False:
            code, blob, _err = git("cat-file", "blob", f"HEAD:{name}")
            if code == 0 and not _whole(have, blob) and (not have.strip(b"\0") or _begins(have, blob)):
                short.append(name)
    return short, missing


def restore_code(root: Path, names: list[str], git: Git | None = None) -> bool:
    if not names:
        return True
    git = git or git_of(Path(root))
    code, _out, _err = git("checkout", "-q", "HEAD", "--pathspec-from-file=-", "--pathspec-file-nul",
                           data=b"\0".join(os.fsencode(name) for name in names))
    return code == 0


# ── the update's own record, for a checkout whose modules do not import ─────────

#: A record in one of these, with no process behind it, is an update that was cut off.
CUT_OFF = {"update": ("started", "backed_up", "fast_forwarded", "dependencies_installed", "rolling_back"),
           "rollback": ("started", "rolling_back")}


def read_record(path: Path) -> dict | None:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def is_cut_off(record: dict) -> bool:
    return record.get("phase") in CUT_OFF.get(str(record.get("kind")), ())


def step_of(record: dict) -> str:
    """What an update that was cut off was doing, in words."""
    if record.get("kind") == "rollback" or record.get("phase") == "rolling_back":
        return "going back to the previous version"
    phase = record.get("phase")
    if phase == "fast_forwarded":
        return "installing packages" if record.get("dependencies_changed") else "finishing the new files"
    if phase == "dependencies_installed":
        return "getting ready to restart"
    if record.get("merge_started"):
        return "writing the new files"
    if record.get("stashing"):
        return "setting your changes aside"
    return "backing up"


def record_path() -> Path:
    """The record of the update in flight. Without the module that knows the data root, the two
    places it can be for the default profile."""
    try:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from agents.core.paths import data_root

        return data_root() / "update" / "current.json"
    except Exception:  # noqa: BLE001 — that module is one of those that may be damaged
        # agents/core/env_alias.py folds the two spellings, and it may be damaged too
        home = next((v for what in ("HOME", "MEMORY_DIR") for spelling in ("NERVA_", "JARVIS_")
                     if (v := os.environ.get(spelling + what, "").strip())), "")
        return (Path(home).expanduser() if home else REPO_ROOT / "memory_logs") / "update" / "current.json"


def _alive(pid: object) -> bool:
    """Whether a process with this number runs: enough to leave its work alone."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid == os.getpid():
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)   # type: ignore[attr-defined]
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)                    # type: ignore[attr-defined]
        return bool(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _working(mark: object) -> bool:
    """Whether the process a record names still runs. Its number may be another program's after a
    restart of the computer: the start time tells, where the module that reads it loads."""
    if not isinstance(mark, dict) or not _alive(mark.get("pid")):
        return False
    try:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from agents.core.exec_cache import _pid_alive

        return _pid_alive(mark["pid"], str(mark.get("start") or ""))
    except Exception:  # noqa: BLE001 — that module may be damaged: then the number alone counts
        return True


def clear_git_locks(root: Path, helper: object, branch: object, git: Git, say: Callable[[str], None],
                    wait: float = 5.0) -> str | None:
    """Remove the lock files the update's own git left when it was stopped: the one that still
    blocks git, or None. Only when the record says that a git of the update was at work
    (``helper``), and only a lock from that time: any other one belongs to another program."""
    began = float(helper.get("at") or 0) if isinstance(helper, dict) else None
    names = ["index.lock", "HEAD.lock", "ORIG_HEAD.lock", "refs/stash.lock", "logs/refs/stash.lock"]
    if branch:
        names.append(f"refs/heads/{branch}.lock")
    for name in names:
        code, out, _ = git("rev-parse", "--git-path", name)
        if code != 0 or not out.strip():
            continue
        path = Path(root) / os.fsdecode(out.strip())      # an absolute answer stays as it is
        until = time.monotonic() + wait
        try:
            while path.exists() and time.monotonic() < until and time.time() - path.stat().st_mtime < wait:
                time.sleep(0.2)                       # a git command of the owner ends in this time
            if not path.exists():
                continue
            if began is None or not began - 300 - wait <= path.stat().st_mtime <= began + 300 + wait:
                return str(path)
            path.unlink()
            say(f"removed {name}, which the git that was cut off left behind")
        except OSError:
            return str(path)
    return None


def mend_checkout(root: Path = REPO_ROOT, path: Path | None = None, git: Git | None = None,
                  say: Callable[[str], None] = lambda line: None) -> str | None:
    """Put the files back without Nerva's own modules: what was done, or None when there was
    nothing of an update to put back, or something is in the way (*say* gets what). The record then
    says ``rolling_back``: the code that is back finishes the rest (packages, data, the owner's
    changes) with its full rules."""
    path = path or record_path()
    record = read_record(path)
    if record is None or not is_cut_off(record):
        return None
    if record.get("merge_started") is False and record.get("kind") == "update":
        return None
    if busy := next((mark for key in ("runner", "helper") if _working(mark := record.get(key))), None):
        say(f"process {busy['pid']} is working on the update that is on record: wait until it has finished")
        return None
    base, other = str(record.get("from")), str(record.get("to"))
    if record["kind"] == "rollback":
        base, other = other, base
    git = git or git_of(Path(root))
    if lock := clear_git_locks(Path(root), record.get("helper"), record.get("branch"), git, say):
        say(f"another git command holds {lock}: when none runs, delete that file and try again")
        return None
    code, head, _err = git("rev-parse", "--verify", "--quiet", "HEAD")
    if code != 0 or head.decode().strip() not in (base, other):
        return None
    step = step_of(record)
    done = put_back(Path(root), base, other, git)
    if not done["ok"]:
        say(f"git could not put them back: {done['problem']}")
        return None
    if record["phase"] != "rolling_back" and record["kind"] == "update":
        record.setdefault("interrupted_at", step)
        record["never_served"] = not record.get("boots")
        record["pip_ran"] = record["phase"] in ("fast_forwarded", "dependencies_installed")
        record["phase"] = "rolling_back"
    record.setdefault("log", []).append(f"files put back on {base[:12]} without Nerva's modules")
    tmp = path.with_name(f".{path.name}.mend")
    tmp.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
    return f"cut off while {step}; the files are back on {base[:12]}"


# ── the packages ───────────────────────────────────────────────────────────────

def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _applies(marker: str) -> bool | None:
    """Whether a lock line is meant for this computer; None when nothing here can tell."""
    if not marker:
        return True
    answer = None
    for module in ("packaging.markers", "pip._vendor.packaging.markers"):
        try:
            answer = bool(importlib.import_module(module).Marker(marker).evaluate())
            break
        except Exception as exc:  # noqa: BLE001 — a damaged environment: the next one may load
            answer = None
            logger.debug("%s cannot read a marker (%s)", module, type(exc).__name__)
    return answer


def lock_rows(text: str) -> list[tuple[str, str, str, str]]:
    """``(name, version, marker, the whole line)`` for each requirement of the lock."""
    rows = []
    for line in re.sub(r"\\\r?\n", " ", text).splitlines():
        line = line.split(" #", 1)[0].strip()
        match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)\s*(?:;(.*?))?(?=\s--hash|$)", line)
        if match:
            rows.append((_canonical(match[1]), match[2], (match[3] or "").strip(), line))
    return rows


def package_problems(lock_text: str, path: list[str] | None = None) -> dict[str, str]:
    """The packages of the lock that are not here as it pins them: name → ``missing``,
    ``version X`` or ``damaged``. *path* names the folders to look in (default: this Python's)."""
    here: dict[str, importlib.metadata.Distribution] = {}
    for dist in importlib.metadata.distributions(**({} if path is None else {"path": path})):
        try:
            name = dist.metadata["Name"]
        except Exception:  # noqa: BLE001 — a half-written description names nothing
            name = None
        if name:
            here.setdefault(_canonical(name), dist)
    out: dict[str, str] = {}
    for name, version, marker, _line in lock_rows(lock_text):
        applies = _applies(marker)
        dist = here.get(name)
        if applies is False:
            continue
        if dist is None:
            if applies:
                out[name] = "missing"
        elif dist.version != version:
            out[name] = f"version {dist.version or 'unknown'}"
        elif _damaged(dist):
            out[name] = "damaged"
    return out


def _damaged(dist: importlib.metadata.Distribution) -> bool:
    """Whether a file of the package is gone or cut short. Its list is read here, because
    ``dist.files`` leaves out what is not there."""
    listed = dist.read_text("RECORD")
    if not listed:
        return True          # no list of its files: the install of it did not finish
    for name, _hash, size in (row for row in csv.reader(listed.splitlines()) if len(row) == 3):
        if name.startswith("..") or name.endswith(".pyc") or os.path.isabs(name):
            continue
        try:
            found = os.stat(str(dist.locate_file(name))).st_size
        except OSError:
            return True
        if size.isdigit() and found != int(size):
            return True
    return False


# ── the environment ────────────────────────────────────────────────────────────

def _bootstrap(root: Path):
    spec = importlib.util.spec_from_file_location("_nerva_repair_bootstrap", root / "scripts" / "bootstrap.py")
    if spec is None or spec.loader is None:
        raise OSError("scripts/bootstrap.py cannot be read")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _starts(argv: list[str]) -> bool:
    try:
        return subprocess.run(argv, capture_output=True, timeout=60, stdin=subprocess.DEVNULL,  # nosec B603
                              check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def environment(root: Path, say: Callable[[str], None], *, change: bool = True) -> tuple[Path | None, str | None]:
    """``(the environment's Python, None)`` once it starts and has pip, else ``(None, the problem)``."""
    root = Path(root)
    boot = _bootstrap(root)
    venv, python = root / boot.VENV_DIR, boot.venv_python(root)
    if not _starts([str(python), "-c", "pass"]):
        problem = "it has no environment (.venv)" if not os.path.lexists(venv) else "the Python in .venv does not start"
        if not change:
            return None, problem
        good, reason = boot.check_python()
        if not good:
            return None, f"{problem}, and this Python cannot make one ({reason})"
        if os.path.lexists(venv):
            aside = root / f"{boot.VENV_DIR}.damaged-{time.strftime('%Y%m%d-%H%M%S')}"
            try:
                os.replace(venv, aside)
            except OSError as exc:
                return None, f"{problem}, and it cannot be moved aside ({exc.strerror}): close Nerva and try again"
            say(f"{problem}: kept as {aside.name}, making a new one")
        base = getattr(sys, "_base_executable", None) or sys.executable
        try:
            boot.ensure_venv(root, python=base)
        except boot.BootstrapError as exc:
            return None, str(exc)
        if not _starts([str(python), "-c", "pass"]):
            return None, "the new environment does not start"
    if not _starts([str(python), "-m", "pip", "--version"]):
        if not change:
            return None, "pip is missing or damaged"
        say("pip is missing or damaged: putting it back")
        subprocess.run([str(python), "-m", "ensurepip", "--upgrade", "--default-pip"],  # nosec B603
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=300, check=False)
        if not _starts([str(python), "-m", "pip", "--version"]):
            return None, f"pip could not be put back: run `{python} -m ensurepip --upgrade` and read its answer"
    return python, None


# ── the command ────────────────────────────────────────────────────────────────

GIT_MISSING = ("git is not installed, or the installed one does not start. Install it again "
               "(Windows: https://git-scm.com/download/win), then run this again")


def _say(text: str) -> None:
    print(text, flush=True)


def _imports(python: Path, root: Path) -> bool:
    return _starts([str(python), "-c", f"import sys; sys.path.insert(0, {str(root)!r}); "
                                       "import agents.cli.nerva, agents.core.hub_update_repair"])


def main(argv: list[str] | None = None, *, root: Path = REPO_ROOT, say: Callable[[str], None] = _say) -> int:
    parser = argparse.ArgumentParser(description="Repair an install after an update that was cut off, "
                                                 "without touching your data.")
    parser.add_argument("--check", action="store_true", help="only say what is damaged")
    parser.add_argument("--files", action="store_true", help="also put back code files that are missing")
    parser.add_argument("--update", action="store_true", help="repair, then update to the newest commit")
    parser.add_argument("--stash", action="store_true", help="with --update: set your own changes to the code aside")
    args = parser.parse_args(argv)
    program, git = find_git(), None
    if (root / ".git").exists():
        if program is None:
            say(f"git: {GIT_MISSING}")
            return 1
        if program != "git":
            say(f"git: the one on the PATH does not run; using {program}")
        git = git_of(root, program)
        if not args.check and (mended := mend_checkout(root, git=git, say=lambda line: say(f"files: {line}"))):
            say(f"files: {mended}")
        if any(BOOTSTRAP in names for names in damaged_code(root, git)):      # what follows needs it whole
            say(f"files: 1 missing or cut short: {BOOTSTRAP}")
            if args.check or not restore_code(root, [BOOTSTRAP], git):
                say(f"files: {'run this without --check' if args.check else '`git checkout HEAD -- ' + BOOTSTRAP + '`'}"
                    " puts it back")
                return 1
    python, problem = environment(root, say, change=not args.check)
    if python is None:
        say(f"environment: {problem}")
        return 1
    loads = _imports(python, root)
    if git is not None and (args.files or not loads):
        short, missing = damaged_code(root, git)
        if bad := short + missing:
            say(f"files: {len(bad)} missing or cut short: {', '.join(bad[:5])}{', ...' if len(bad) > 5 else ''}")
            if args.check or not restore_code(root, bad, git):
                say("files: " + ("run this without --check to put them back" if args.check
                                 else "git could not put them back; `git status` says why"))
                return 1
            say("files: put back as this version has them")
            loads = _imports(python, root)
    if not loads:
        record = read_record(record_path())
        if args.check and record and is_cut_off(record):
            say(f"update: cut off while {step_of(record)}; run this without --check to put it right")
            return 1
        say("files: Nerva's own modules do not load, and git finds nothing cut off to put back. "
            "`git status` lists the files that differ from the version you have" if git is not None else
            "files: Nerva's own modules do not load. This copy is no git checkout: unpack the release archive of your "
            "version over this folder again (docs/UPGRADE.md), then run this again")
        return 1
    command = [str(python), str(root / "scripts" / "nerva.py"), "update"]
    code = subprocess.call([*command, "repair", *(["--check"] if args.check else [])], cwd=root)  # nosec B603
    if code == 0 and args.update and not args.check:
        code = subprocess.call([*command, "apply", "--offline", "--yes",  # nosec B603
                                *(["--stash"] if args.stash else [])], cwd=root)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
