"""The hub as a task of the Windows Task Scheduler, for ``nerva service`` (H016).

It needs no administrator and no other program: the task runs as the user who made it, starts at
their sign-in and stores no password. What it runs is ``scripts/service_keeper.py``, which starts a
hub that crashed again. ``schtasks.exe`` comes from the system folder only. Its words are in the
language of Windows, so nothing here reads them: a task is found by its exit status, and its state
by the number in the column *Last Result*.
"""
from __future__ import annotations

import hashlib
import os
import subprocess  # nosec B404 - list2cmdline only
import tempfile
from collections.abc import Callable
from html import escape
from pathlib import Path

from agents.core.service_status import TASK_RUNNING, schtasks_path, task_result

Run = Callable[[list[str]], tuple[int, str]]
#: Not started since it was made.
NEVER_RUN = 267011
#: ``schtasks /End`` ended it.
ENDED = 267014


def mark(root: Path) -> str:
    """What says that this command made the task, for the checkout *root*: plain ASCII, since a
    path may not survive the way back through the console's code page."""
    from agents.cli.service_install import MARKER

    return f"Nerva hub, {MARKER} [{hashlib.sha256(os.path.normcase(str(root)).encode()).hexdigest()[:16]}]"


def _binary() -> str:
    from agents.cli.service_install import ServiceError

    found = schtasks_path()
    if found is None:
        raise ServiceError("schtasks.exe was not found in the system folder")
    return found


def current_user() -> str:
    """The user the task belongs to, as ``DOMAIN\\name``: only their own sign-in may start it."""
    if os.name == "nt":
        import ctypes

        size = ctypes.c_ulong(512)
        name = ctypes.create_unicode_buffer(size.value)
        if ctypes.windll.secur32.GetUserNameExW(2, name, ctypes.byref(size)):   # NameSamCompatible
            return name.value
    return f"{os.environ.get('USERDOMAIN', '.')}\\{os.environ.get('USERNAME', '')}"


def windowed(python: str) -> str:
    """``pythonw.exe`` beside *python*: a task with a console would show its window."""
    beside = Path(python).with_name("pythonw.exe")
    return str(beside) if beside.is_file() else python


def definition(python: str, root: Path, arguments: list[str], user: str) -> str:
    words = subprocess.list2cmdline([str(root / "scripts" / "service_keeper.py"), *arguments])
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in f"{python}{root}{words}{user}"):
        from agents.cli.service_install import ServiceError

        raise ServiceError("the interpreter, checkout or data path holds a control character")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{escape(mark(root))}</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{escape(user)}</UserId></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{escape(user)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author"><Exec><Command>{escape(windowed(python))}</Command><Arguments>{escape(words)}</Arguments><WorkingDirectory>{escape(str(root))}</WorkingDirectory></Exec></Actions>
</Task>
"""


def create(name: str, xml: str, run: Run) -> tuple[int, str]:
    """Register the task, in place of one of that name. The file is only the way in."""
    fd, path = tempfile.mkstemp(prefix="nerva-service-", suffix=".xml")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(xml.encode("utf-16"))
        return run([_binary(), "/Create", "/TN", name, "/XML", path, "/F"])
    finally:
        os.unlink(path)


def owner(name: str, root: Path, run: Run) -> bool | None:
    """Whether this checkout's command made the task *name*; None when there is no such task."""
    code, said = run([_binary(), "/Query", "/TN", name, "/XML"])
    return None if code else mark(root) in said.replace("\0", "")


def last_result(name: str, run: Run) -> int | None:
    code, said = run([_binary(), "/Query", "/TN", name, "/FO", "CSV", "/V", "/NH"])
    return None if code else task_result(said)


def command(name: str, action: str) -> list[str]:
    return [_binary(), {"start": "/Run", "end": "/End", "delete": "/Delete"}[action], "/TN", name,
            *(["/F"] if action == "delete" else [])]


__all__ = ["ENDED", "NEVER_RUN", "TASK_RUNNING", "command", "create", "current_user", "definition", "last_result", "mark", "owner"]
