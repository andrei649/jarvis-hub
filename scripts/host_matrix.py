#!/usr/bin/env python3
"""What Nerva can do on Windows itself and in its Linux (WSL 2), tried on the computer where this runs (H626).

    python scripts/host_matrix.py                  # try each line here, and compare with what the guide says
    python scripts/host_matrix.py --expect wsl     # fail unless this is that side: windows or wsl
    python scripts/host_matrix.py --json FILE      # also write the answers to FILE
    python scripts/host_matrix.py --write          # put the table into docs/WINDOWS.md
    python scripts/host_matrix.py --tests          # the test files that both sides run
    python scripts/host_matrix.py --same A B       # two JUnit files: the same tests, all of them run and passed

:data:`ROWS` is the one list. The table of the guide is made from it, and each line of it is a small program that
tries the thing in a folder of its own and takes it away again. It starts no hub, sends nothing and changes no setting.
A line that says "yes" and does not work here, or "no" and does, ends the run with 1. Something that has to be
installed first and is not there is named and is no difference. ``.github/workflows/h626-windows-wsl-native.yml`` runs
this and the tests on both sides of one computer.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import stat
import sys
import tempfile
import xml.etree.ElementTree as ET  # nosec B405 - the reports of our own test runs
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

GUIDE = ROOT / "docs" / "WINDOWS.md"
BEGIN, END = "<!-- host-matrix: python scripts/host_matrix.py --write -->", "<!-- /host-matrix -->"
WORKS, MISSING, NOT_HERE = "works", "missing", "no"

#: What both sides run, the restart and the files first. No case of these may be skipped on either side.
TESTS = (
    "tests/test_h626_restart_and_files.py",
    "tests/test_h217_launch_native.py",
    "tests/test_h011_ntfs_project_restore.py",
    "tests/test_h643_two_branches_rollback.py",
    "tests/test_sw01_runtime_rehearsal.py",
    "tests/test_h302_process_tree.py",
)

Answer = tuple[str, str]


# ── what each line tries ─────────────────────────────────────────────────────


def _run(place: Path, *argv: str) -> dict:
    from agents.core.environments.local_transport import LocalHostTransport

    return asyncio.run(LocalHostTransport([place]).run(list(argv), timeout=60))


def _said(done: dict) -> str:
    return str(done.get("detail") or done.get("reason") or f"it ended with {done.get('exit_code')}: {done.get('stderr', '')[:200]}")


def files(place: Path) -> Answer:
    from agents.core.file_tools import FileScope, FileTools, SnapshotStore

    root = place / "files"
    root.mkdir()
    tools = FileTools(FileScope([root]), snapshots=SnapshotStore(place / "kept"))
    before, after = "ț one\r\ntwo\r\n", "ț one\r\nthree\r\n"
    (root / "ț.txt").write_bytes(before.encode())

    async def go() -> dict:
        changed = await tools.write_file({"path": "ț.txt", "content": after}, approved=True)
        if not changed.get("ok") or (root / "ț.txt").read_bytes() != after.encode():
            return changed
        return changed if tools.restore_snapshot(changed["snapshot_ref"]) else {"reason": "it could not be put back"}

    done = asyncio.run(go())
    ok = done.get("ok") and (root / "ț.txt").read_bytes() == before.encode()
    return (WORKS, "a file was changed and put back, byte for byte") if ok else (NOT_HERE, _said(done))


def undo_command(place: Path) -> Answer:
    from agents.core.file_checkpoint_history import HISTORY_SUPPORTED, FileCheckpointHistory
    from agents.core.file_tools import FileScope, SnapshotStore

    if not HISTORY_SUPPORTED:
        return NOT_HERE, "this system has no way to keep the files of a folder"
    root = place / "command"
    root.mkdir()
    (root / "keep.txt").write_bytes(b"before\n")
    history = FileCheckpointHistory(SnapshotStore(place / "history"), FileScope([root]))
    kept = history.begin_scope(root, source_kind="terminal_invocation", source_key="host-matrix")
    done = _run(root, sys.executable, "-c", "import os; os.remove('keep.txt')")
    history.finish_scope(kept["id"], reaped=True)
    if not done.get("ok") or (root / "keep.txt").exists():
        return NOT_HERE, _said(done)
    history.restore_group(kept["id"])
    back = (root / "keep.txt").is_file() and (root / "keep.txt").read_bytes() == b"before\n"
    return (WORKS, "a file that a command deleted came back") if back else (NOT_HERE, "the deleted file did not come back")


def private_file(place: Path) -> Answer:
    from agents.core.persistence.private_file import atomic_private_write

    path = place / "private.json"
    atomic_private_write(path, lambda stage: stage.write_text("{}", encoding="utf-8"))     # on Windows it checks the ACL itself
    if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) & 0o077:
        return NOT_HERE, "others may read it"
    return WORKS, "only this account can read it"


def programs(place: Path) -> Answer:
    done = _run(place, sys.executable, "-c", "print('ț')")
    return (WORKS, "a program ran and its text arrived whole") if done.get("stdout", "").strip() == "ț" else (NOT_HERE, _said(done))


def package_tools(place: Path) -> Answer:
    done = _run(place, "npm", "--version")
    if done.get("ok"):
        return WORKS, f"npm {done['stdout'].strip()[:20]}"
    return MISSING, _said(done) if done.get("detail") else "npm is not installed"


def bash(place: Path) -> Answer:
    done = _run(place, "bash", "-c", "exit 0")
    return (WORKS, "bash ran") if done.get("ok") else (MISSING, _said(done))


def job_scripts(place: Path) -> Answer:
    from agents.core.autonomy.jobs_scripts import SCRIPTS_SUPPORTED

    return (WORKS, "a job may run a Python script") if SCRIPTS_SUPPORTED else (NOT_HERE, "refused on this system")


def files_page(place: Path) -> Answer:
    from agents.core.file_browser import SUPPORTED

    return (WORKS, "folders can be opened without following a link") if SUPPORTED else (NOT_HERE, "no folder is approved here")


def held(place: Path) -> Answer:
    from agents.core.security.child_network import can_hold

    return (WORKS, "a program ran in a network of its own") if can_hold() else (
        NOT_HERE, "programs are not started while you restrict where Nerva may connect")


def shut_in(place: Path) -> Answer:
    from agents.core.codeintel.lsp.confine import isolation

    found = isolation()
    if found == "bwrap":
        return WORKS, "bubblewrap shuts a program into a folder"
    return (NOT_HERE, "this system has no bubblewrap") if os.name == "nt" else (MISSING, "bubblewrap is not installed or may not run")


def container(place: Path) -> Answer:
    done = _run(place, "docker", "version", "--format", "{{.Server.Os}}")
    if done.get("ok") and "linux" in done["stdout"]:
        return WORKS, "Docker runs Linux containers"
    return MISSING, "no Docker with Linux containers answers"


def browser(place: Path) -> Answer:
    from agents.core.browser_runtime import _chrome_binary

    found = _chrome_binary()
    return (WORKS, found) if found else (MISSING, "Google Chrome or Chromium is not installed on this side")


def keychain(place: Path) -> Answer:
    from agents.core.security import os_keychain

    found = os_keychain.here()
    usable = [name for name, missing in found.items() if not missing]
    return (WORKS, ", ".join(usable)) if usable else (MISSING, "; ".join(found.values()) or "no keychain")


def at_sign_in(place: Path) -> Answer:
    if os.name == "nt":
        found = shutil.which("schtasks")
        return (WORKS, "the Task Scheduler starts it at sign-in") if found else (NOT_HERE, "schtasks is not there")
    return (WORKS, "systemd starts it") if Path("/run/systemd/system").is_dir() else (MISSING, "systemd does not run in this Linux")


def clipboard(place: Path) -> Answer:
    from agents.cli import nerva
    from agents.core.env_config import process_env

    argv = nerva._clipboard_command(sys.platform, process_env, shutil.which, wsl=nerva._is_wsl())
    return (WORKS, Path(argv[0]).name) if argv else (NOT_HERE, "no program reads a picture from the clipboard")


def certificates(place: Path) -> Answer:
    from agents.core.tls_trust import SYSTEM_STORE, trust_context

    if not SYSTEM_STORE:
        return NOT_HERE, "name the company's file in NERVA_CA_BUNDLE"
    return WORKS, f"{len(trust_context().get_ca_certs())} certificates, with those of Windows"


def windows_programs(place: Path) -> Answer:
    from agents.core.host_probe import detect_desktop_platform

    found = detect_desktop_platform()
    return (WORKS, "the desktop of Windows") if found == "windows" else (NOT_HERE, "it sees only the windows of this Linux")


def awake(place: Path) -> Answer:
    from agents.core.power import backend_name

    return (WORKS, backend_name()) if backend_name() else (NOT_HERE, "nothing on this side can hold the computer awake")


def graphics_card(place: Path) -> Answer:
    from agents.core.hardware import detect_gpu

    name = str(detect_gpu().get("name"))
    return (MISSING, "no driver answers") if name in ("none", "unknown") else (WORKS, name)


def other_spelling(place: Path) -> Answer:
    from agents.core.wsl_paths import drives, local_spelling

    if os.name == "nt":
        found = Path(local_spelling("/mnt/c/"))
    elif "c" in drives():
        found = Path(local_spelling("C:\\"))
    else:
        return MISSING, "the drives of Windows are not mounted"
    return (WORKS, str(found)) if (found / "Windows").is_dir() else (NOT_HERE, f"{found} is not the drive of Windows")


@dataclass(frozen=True)
class Row:
    name: str
    what: str
    windows: str
    wsl: str
    tries: Callable[[Path], Answer]

    def says(self, side: str) -> str:
        return self.windows if side == "windows" else self.wsl


ROWS = (
    Row("files", "Read, change and delete files in your folders, and take a change back", "yes", "yes", files),
    Row("undo-command", "Bring back what a command deleted", "yes", "yes", undo_command),
    Row("private-files", "Keep its own data readable for your account alone", "yes", "yes, on the drive of the Linux", private_file),
    Row("programs", "Run a program after your yes", "yes", "yes", programs),
    Row("package-tools", "Run `npm`, `npx` and the like", "yes, with Node.js for Windows", "yes, with Node.js in the Linux", package_tools),
    Row("bash", "Run a `bash` script", "yes, with Git for Windows", "yes", bash),
    Row("other-spelling", "Read a path that you copied from the other side", "yes", "yes", other_spelling),
    Row("job-scripts", "Let a job run a Python script", "yes", "yes", job_scripts),
    Row("files-page", "Show folders under **Settings → Files**", "yes", "yes", files_page),
    Row("held", "Run programs while you limit where Nerva may connect", "no: they are not started", "yes", held),
    Row("shut-in", "Shut a coding agent, or a sub-agent's commands, into a copy of the project", "no: they are not started",
        "yes, with `bubblewrap`", shut_in),
    Row("container", "Run Python that the model wrote in a container", "yes, with Docker", "yes, with Docker", container),
    Row("browser", "Use its own browser", "yes, with Google Chrome", "yes, with Chrome or Chromium in the Linux", browser),
    Row("windows-programs", "See and use the programs on your Windows desktop", "yes", "no", windows_programs),
    Row("clipboard", "Take a picture from the clipboard into `nerva chat`", "yes", "yes", clipboard),
    Row("keychain", "Keep the key of its encrypted store in a keychain", "yes", "yes, with a keyring or `pass` in the Linux", keychain),
    Row("certificates", "Trust what Windows trusts, such as a company's proxy", "yes", "no: name the file in `NERVA_CA_BUNDLE`", certificates),
    Row("at-sign-in", "Start by itself (`nerva service install`)", "yes, when you sign in", "yes, when the Linux starts, with `systemd`", at_sign_in),
    Row("awake", "Keep the computer awake while it answers", "yes", "no", awake),
    Row("graphics-card", "Read the memory of an NVIDIA card", "yes, with its driver", "yes, with the driver of Windows", graphics_card),
)


# ── the table, the comparison, the run ───────────────────────────────────────


def table() -> str:
    lines = ["| Nerva can | on Windows itself | in WSL 2 |", "|---|---|---|"]
    return "\n".join([*lines, *(f"| {row.what} | {row.windows} | {row.wsl} |" for row in ROWS)])


def with_table(text: str) -> str:
    head, _begin, rest = text.partition(BEGIN)
    _old, _end, tail = rest.partition(END)
    if not _begin or not _end:
        raise SystemExit(f"{GUIDE.name} has lost the marks around its table")
    return f"{head}{BEGIN}\n{table()}\n{END}{tail}"


def differs(says: str, state: str) -> bool:
    """Whether the guide's word and the answer cannot both be true. Something to install first is named in the guide."""
    if says.startswith("no"):
        return state == WORKS
    return state == NOT_HERE or (state == MISSING and ", with" not in says)


def tried(side: str) -> list[dict]:
    answers = []
    for row in ROWS:
        with tempfile.TemporaryDirectory(prefix="nerva-matrix-", ignore_cleanup_errors=True) as folder:
            try:
                state, detail = row.tries(Path(folder).resolve())
            except Exception as exc:                      # one line that breaks says so, and the others are still tried
                state, detail = NOT_HERE, f"{type(exc).__name__}: {exc}"
        says = row.says(side) if side else ""
        answers.append({"name": row.name, "what": row.what, "state": state, "detail": detail, "guide": says,
                        "differs": bool(side) and differs(says, state)})
    return answers


def same_tests(first: Path, second: Path) -> list[str]:
    """What keeps two reports from being the same tests, all of them run and passed. Empty when they are."""
    problems, ran = [], []
    for path in (first, second):
        cases = {f"{case.get('classname')}::{case.get('name')}": case
                 for case in ET.parse(path).getroot().iter("testcase")}  # nosec B314 - written by our own test run
        ran.append(set(cases))
        problems += [f"{path.name}: {name} {bad.tag}" for name, case in cases.items()
                     for bad in case if bad.tag in ("skipped", "failure", "error")]
        problems += [f"{path.name}: no test of {name} ran" for name in TESTS
                     if not any(case.startswith(name[:-3].replace("/", ".") + "::") for case in cases)]
    problems += [f"only in {first.name}: {name}" for name in sorted(ran[0] - ran[1])]
    problems += [f"only in {second.name}: {name}" for name in sorted(ran[1] - ran[0])]
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--expect", choices=("windows", "wsl"))
    parser.add_argument("--json", type=Path, metavar="FILE")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--tests", action="store_true")
    parser.add_argument("--same", type=Path, nargs=2, metavar=("A", "B"))
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if args.tests:
        print("\n".join(TESTS))
        return 0
    if args.write:
        GUIDE.write_text(with_table(GUIDE.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
        return 0
    if args.same:
        problems = same_tests(*args.same)
        print("\n".join(problems) or "Both sides ran the same tests, and all of them passed.")
        return 1 if problems else 0

    from agents.core.host_programs import side

    here = side()
    if args.expect and here != args.expect:
        print(f"This is {here or 'neither Windows nor WSL'}, not {args.expect}.")
        return 1
    answers = tried(here)
    print({"windows": "Windows itself", "wsl": "WSL"}.get(here, "Neither Windows nor WSL: there is nothing to compare with"))
    for answer in answers:
        mark = "DIFFERS" if answer["differs"] else {WORKS: "yes", MISSING: "not yet", NOT_HERE: "no"}[answer["state"]]
        print(f"  {mark:8} {answer['what']}: {answer['detail']}")
    if args.json:
        args.json.write_text(json.dumps({"side": here, "answers": answers}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    wrong = [answer for answer in answers if answer["differs"]]
    if wrong:
        print(f"{len(wrong)} of {len(answers)} lines are not as docs/WINDOWS.md says.")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
