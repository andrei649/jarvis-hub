"""windows_box.py — start one program in an AppContainer and a job, and stay until it ends.

Run as ``python -I windows_box.py <JSON>``: it stands between the hub and the language server the way
``bwrap`` does on Linux, passes the three standard streams on, and exits with the server's own code. It
uses the standard library only and imports nothing of Nerva, so ``-I`` can be given.

* **AppContainer without a capability**: Windows refuses the program every file that does not name the
  container or all containers, and every network address, this machine's own included.
* **Job object**: a ceiling on memory and on the number of processes, and an end of the whole tree when
  this process ends, however it ends.

The JSON: ``container`` (its name), ``argv``, ``cwd``, ``memory`` (bytes), ``processes``. What the
container may read or write is granted beforehand (:mod:`.confine_windows`).
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess  # nosec B404 — list2cmdline only: Windows' own quoting, no process is started with it
import sys

if sys.platform == "win32":
    import ctypes.wintypes as wt

    ALREADY_EXISTS = 0x800700B7
    KILL_ON_CLOSE, PROCESS_MEMORY, JOB_MEMORY, ACTIVE_PROCESSES = 0x2000, 0x100, 0x200, 0x8
    HANDLE_LIST, SECURITY_CAPABILITIES = 0x20002, 0x20009
    SUSPENDED, UNICODE_ENVIRONMENT, EXTENDED_STARTUPINFO, DETACHED = 0x4, 0x400, 0x80000, 0x8

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

    class BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wt.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wt.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wt.DWORD), ("SchedulingClass", wt.DWORD)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("Basic", BasicLimits), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class SecurityCapabilities(ctypes.Structure):
        _fields_ = [("AppContainerSid", ctypes.c_void_p), ("Capabilities", ctypes.c_void_p),
                    ("CapabilityCount", wt.DWORD), ("Reserved", wt.DWORD)]

    class StartupInfoEx(ctypes.Structure):
        _fields_ = [("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR), ("lpTitle", wt.LPWSTR),
                    ("dwX", wt.DWORD), ("dwY", wt.DWORD), ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD),
                    ("dwXCountChars", wt.DWORD), ("dwYCountChars", wt.DWORD), ("dwFillAttribute", wt.DWORD),
                    ("dwFlags", wt.DWORD), ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD),
                    ("lpReserved2", ctypes.c_void_p), ("hStdInput", wt.HANDLE), ("hStdOutput", wt.HANDLE),
                    ("hStdError", wt.HANDLE), ("lpAttributeList", ctypes.c_void_p)]

    class ProcessInformation(ctypes.Structure):
        _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE), ("dwProcessId", wt.DWORD), ("dwThreadId", wt.DWORD)]

    for name, restype, argtypes in (
            ("CreateJobObjectW", wt.HANDLE, (ctypes.c_void_p, wt.LPCWSTR)),
            ("SetInformationJobObject", wt.BOOL, (wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD)),
            ("AssignProcessToJobObject", wt.BOOL, (wt.HANDLE, wt.HANDLE)),
            ("ResumeThread", wt.DWORD, (wt.HANDLE,)),
            ("TerminateProcess", wt.BOOL, (wt.HANDLE, wt.UINT)),
            ("WaitForSingleObject", wt.DWORD, (wt.HANDLE, wt.DWORD)),
            ("GetExitCodeProcess", wt.BOOL, (wt.HANDLE, ctypes.POINTER(wt.DWORD))),
            ("GetStdHandle", wt.HANDLE, (wt.DWORD,)),
            ("SetHandleInformation", wt.BOOL, (wt.HANDLE, wt.DWORD, wt.DWORD)),
            ("LocalFree", ctypes.c_void_p, (ctypes.c_void_p,)),
            ("InitializeProcThreadAttributeList", wt.BOOL,
             (ctypes.c_void_p, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.c_size_t))),
            ("UpdateProcThreadAttribute", wt.BOOL,
             (ctypes.c_void_p, wt.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p)),
            ("CreateProcessW", wt.BOOL,
             (wt.LPCWSTR, wt.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wt.BOOL, wt.DWORD, ctypes.c_void_p, wt.LPCWSTR,
              ctypes.POINTER(StartupInfoEx), ctypes.POINTER(ProcessInformation)))):
        function = getattr(kernel32, name)
        function.restype, function.argtypes = restype, argtypes
    userenv.CreateAppContainerProfile.restype = ctypes.c_uint32
    userenv.CreateAppContainerProfile.argtypes = (wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_void_p, wt.DWORD,
                                                  ctypes.POINTER(ctypes.c_void_p))
    userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_uint32
    userenv.DeriveAppContainerSidFromAppContainerName.argtypes = (wt.LPCWSTR, ctypes.POINTER(ctypes.c_void_p))
    userenv.DeleteAppContainerProfile.restype = ctypes.c_uint32
    userenv.DeleteAppContainerProfile.argtypes = (wt.LPCWSTR,)
    advapi32.ConvertSidToStringSidW.restype = wt.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))


def _failed(what: str) -> OSError:
    return OSError(ctypes.get_last_error(), f"{what} failed")


def container(name: str) -> ctypes.c_void_p:
    """The SID of the container *name*, made on first use."""
    sid = ctypes.c_void_p()
    result = userenv.CreateAppContainerProfile(name, name, "Holds a language server that Nerva starts", None, 0,
                                               ctypes.byref(sid))
    if result == ALREADY_EXISTS:
        result = userenv.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(sid))
    if result or not sid.value:
        raise OSError(result, "the AppContainer could not be made")
    return sid


def sid_text(name: str) -> str:
    text = ctypes.c_void_p()
    if not advapi32.ConvertSidToStringSidW(container(name), ctypes.byref(text)) or not text.value:
        raise _failed("ConvertSidToStringSidW")
    try:
        return ctypes.wstring_at(text.value)
    finally:
        kernel32.LocalFree(text)


def forget(name: str) -> None:
    userenv.DeleteAppContainerProfile(name)


def _job(memory: int, processes: int) -> int:
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise _failed("CreateJobObjectW")
    limits = ExtendedLimits()
    limits.Basic.LimitFlags = KILL_ON_CLOSE | PROCESS_MEMORY | JOB_MEMORY | ACTIVE_PROCESSES
    limits.Basic.ActiveProcessLimit = processes
    limits.ProcessMemoryLimit = limits.JobMemoryLimit = memory
    if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise _failed("SetInformationJobObject")
    return job


def run(name: str, argv: list[str], cwd: str, memory: int, processes: int) -> int:
    """Start *argv* in the container, inside a job, wait, and return its exit code."""
    job = _job(memory, processes)                      # held by this process alone: it closes when this one ends
    streams = [kernel32.GetStdHandle(wt.DWORD(-number).value) for number in (10, 11, 12)]
    for handle in streams:
        if not handle or not kernel32.SetHandleInformation(handle, 1, 1):
            raise _failed("a standard stream")
    unique = list(dict.fromkeys(streams))              # Windows refuses a list that names a handle twice
    handles = (wt.HANDLE * len(unique))(*unique)
    rights = SecurityCapabilities(container(name), None, 0, 0)
    size = ctypes.c_size_t()
    kernel32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
    attributes = ctypes.create_string_buffer(size.value)
    if (not kernel32.InitializeProcThreadAttributeList(attributes, 2, 0, ctypes.byref(size))
            or not kernel32.UpdateProcThreadAttribute(attributes, 0, HANDLE_LIST, handles, ctypes.sizeof(handles), None, None)
            or not kernel32.UpdateProcThreadAttribute(attributes, 0, SECURITY_CAPABILITIES, ctypes.byref(rights),
                                                      ctypes.sizeof(rights), None, None)):
        raise _failed("the process attributes")
    startup = StartupInfoEx()
    startup.cb, startup.dwFlags = ctypes.sizeof(startup), 0x100      # STARTF_USESTDHANDLES
    startup.hStdInput, startup.hStdOutput, startup.hStdError = streams
    startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
    process = ProcessInformation()
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
    if not kernel32.CreateProcessW(argv[0], line, None, None, True,
                                   SUSPENDED | UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO | DETACHED,
                                   None, cwd, ctypes.byref(startup), ctypes.byref(process)):
        raise _failed("CreateProcessW")
    if not kernel32.AssignProcessToJobObject(job, process.hProcess):
        problem = _failed("AssignProcessToJobObject")
        kernel32.TerminateProcess(process.hProcess, 1)             # it has not run a single instruction
        raise problem
    for number in (0, 1, 2):                           # the program has its own: its end must be seen by the hub
        os.close(number)
    kernel32.ResumeThread(process.hThread)
    kernel32.WaitForSingleObject(process.hProcess, 0xFFFFFFFF)
    code = wt.DWORD()
    kernel32.GetExitCodeProcess(process.hProcess, ctypes.byref(code))
    return code.value


def main(text: str) -> int:
    asked = json.loads(text)
    try:
        code = run(asked["container"], asked["argv"], asked["cwd"], asked["memory"], asked["processes"])
    except OSError as exc:
        print(f"windows_box: {exc}", file=sys.stderr, flush=True)
        return 125
    return code if code < 0x80000000 else code - 0x100000000         # a crash's code, as the C type has it


if __name__ == "__main__":
    os._exit(main(sys.argv[1]))
