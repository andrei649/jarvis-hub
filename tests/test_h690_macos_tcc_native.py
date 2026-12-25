"""H690 — a permission the owner gave to Nerva's Python on a Mac is still there after Python is upgraded.

macOS keeps Accessibility and Screen Recording per program: the path of its file, and the requirement in the
file's signature. This asks macOS itself. It writes the row that the switch in System Settings writes, starts
the installed Python on its own through launchd, as the hub runs, and lets it ask whether it may.

The switch is the system's permission database, so this runs only on a throw-away Mac whose database can be
written: ``.github/workflows/h690-macos-tcc-native.yml``. It must never run on somebody's own computer.
"""
from __future__ import annotations

import contextlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agents.core import macos_tcc_anchor
from scripts import bootstrap

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or os.environ.get("NERVA_TCC_NATIVE") != "1" or os.environ.get("GITHUB_ACTIONS") != "true",
    reason="writes the permission database of a throw-away Mac (.github/workflows/h690-macos-tcc-native.yml)")

DATABASE = "/Library/Application Support/com.apple.TCC/TCC.db"
SERVICES = {"accessibility": "kTCCServiceAccessibility", "screen": "kTCCServiceScreenCapture"}
ALLOWED = {"accessibility": True, "screen": True}
REFUSED = {"accessibility": False, "screen": False}

PROBE = """
import ctypes, json, os, platform, sys
services = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
services.AXIsProcessTrusted.restype = ctypes.c_bool
graphics = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
graphics.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
name = ctypes.create_string_buffer(4096)
ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath(os.getpid(), name, len(name))
answer = {"accessibility": bool(services.AXIsProcessTrusted()),
          "screen": bool(graphics.CGPreflightScreenCaptureAccess()),
          "program": name.value.decode(), "version": platform.python_version()}
with open(sys.argv[1] + ".part", "w") as out:
    json.dump(answer, out)
os.replace(sys.argv[1] + ".part", sys.argv[1])
"""


def _run(*argv, check=True) -> str:
    done = subprocess.run([str(part) for part in argv], capture_output=True, text=True, timeout=120, check=False)
    assert not check or done.returncode == 0, f"{argv}: {done.returncode} {done.stdout}{done.stderr}"
    return done.stdout


@pytest.fixture(scope="module")
def pythons():
    """Two patch releases of one managed Python: the installed one, and the one it is upgraded to."""
    print(_run("sw_vers"), _run("csrutil", "status", check=False))
    old, new = (Path(os.environ[name]).resolve() for name in ("NERVA_TCC_OLD_PYTHON", "NERVA_TCC_NEW_PYTHON"))
    assert old != new and all(macos_tcc_anchor.is_managed_macos_python(path) for path in (old, new)), (old, new)
    return old, new


def requirement(program: Path) -> str:
    return re.search(r"designated => (.+)", _run("codesign", "-d", "-r-", program)).group(1).strip()


def give(program: Path) -> None:
    """The owner switches both permissions on for *program*: the path and the program's own requirement."""
    blob = program.parent / "requirement.bin"
    _run("csreq", f"-r={requirement(program)}", "-b", blob)
    held = blob.read_bytes().hex()
    blob.unlink()
    _write("".join("INSERT OR REPLACE INTO access (service, client, client_type, auth_value, auth_reason, "
                   f"auth_version, csreq, indirect_object_identifier, flags) VALUES ('{service}', '{program}', "
                   f"1, 2, 4, 1, X'{held}', 'UNUSED', 0);" for service in SERVICES.values()))


def withdraw(program: Path) -> None:
    _write(f"UPDATE access SET auth_value = 0 WHERE client = '{program}';")


def _write(statements: str) -> None:
    _run("sudo", "sqlite3", DATABASE, statements)
    _run("sudo", "killall", "tccd", check=False)        # it reads the database when it starts again
    time.sleep(1)


def ask(program: Path) -> dict:
    """What macOS answers *program* when launchd starts it, so that it answers for itself and for nobody else."""
    folder, label = program.parent.parent, f"ai.nerva.h690.{time.monotonic_ns()}"
    out, job, domain = folder / f"{label}.json", folder / f"{label}.plist", f"gui/{os.getuid()}"
    job.write_bytes(plistlib.dumps({"Label": label, "ProgramArguments": [str(program), "-c", PROBE, str(out)],
                                    "RunAtLoad": True, "StandardErrorPath": f"{out}.err"}))
    _run("launchctl", "bootstrap", domain, job)
    try:
        deadline = time.monotonic() + 60
        while not out.exists():
            errors = Path(f"{out}.err")
            assert time.monotonic() < deadline, errors.read_text() if errors.exists() else "launchd did not start it"
            time.sleep(0.1)
    finally:
        with contextlib.suppress(Exception):
            _run("launchctl", "bootout", f"{domain}/{label}", check=False)
    answer = json.loads(out.read_text())
    print(answer)
    return answer


def may(answer: dict) -> dict:
    return {name: answer[name] for name in SERVICES}


def install(folder: Path, python: Path) -> Path:
    folder = folder.resolve()
    _run(python, "-m", "venv", "--without-pip", folder / ".venv")
    anchored = bootstrap._anchor_macos_venv(folder / ".venv", python=str(python))
    assert anchored["anchored"] is True, anchored
    return folder / ".venv" / "bin" / "python"


def upgrade(program: Path, python: Path) -> None:
    _run(python, "-m", "venv", "--without-pip", "--upgrade", program.parent.parent)
    anchored = bootstrap._anchor_macos_venv(program.parent.parent, python=str(python))
    assert anchored["anchored"] is True, anchored


def test_a_permission_survives_an_upgrade_of_python_and_a_withdrawn_one_stays_withdrawn(tmp_path, pythons):
    old, new = pythons
    program = install(tmp_path, old)
    before = ask(program)
    assert may(before) == REFUSED, "nothing was given yet"
    assert before["program"] == str(program), "macOS keeps the permission of this file"
    give(program)
    given = ask(program)
    assert may(given) == ALLOWED

    upgrade(program, new)
    after = ask(program)
    assert after["version"] != given["version"], "the upgrade did not take place"
    assert after["program"] == str(program) and may(after) == ALLOWED

    withdraw(program)
    assert may(ask(program)) == REFUSED
    upgrade(program, old)
    assert may(ask(program)) == REFUSED, "an upgrade gave back what the owner had withdrawn"


def test_the_requirement_in_the_signature_is_what_keeps_it(tmp_path, pythons, monkeypatch):
    """The same steps with the signature this product wrote before: the permission is gone after the upgrade."""
    real = subprocess.run

    def as_before(argv, **kw):
        if "--requirements" in argv:
            at = argv.index("--requirements")
            argv = [*argv[:at], *argv[at + 2:]]
        return real(argv, **kw)

    def anchor(venv, python):
        report = macos_tcc_anchor.anchor_venv_interpreter(venv, python=python, run=as_before)
        assert report["anchored"] is True, report
        return report

    monkeypatch.setattr(bootstrap, "_anchor_macos_venv", anchor)
    old, new = pythons
    program = install(tmp_path, old)
    assert "cdhash" in requirement(program)
    give(program)
    assert may(ask(program)) == ALLOWED
    upgrade(program, new)
    assert may(ask(program)) == REFUSED


def test_the_permission_is_for_this_file_and_this_signature_only(tmp_path, pythons):
    old, _new = pythons
    program = install(tmp_path / "mine", old)
    other = install(tmp_path / "other", old)
    give(program)
    assert may(ask(program)) == ALLOWED
    assert may(ask(other)) == REFUSED, "another copy of Nerva has its own switch"
    kept = program.with_name("kept")
    shutil.copy2(program, kept)
    stranger = program.with_name("stranger")
    shutil.copy2(old, stranger)
    _run("codesign", "--force", "--sign", "-", "--identifier", "com.example.stranger", stranger)
    os.replace(stranger, program)
    assert may(ask(program)) == REFUSED, "another program took the file's place"
    os.replace(kept, program)
    assert may(ask(program)) == ALLOWED
