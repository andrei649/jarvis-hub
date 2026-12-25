"""The places where an operating system keeps a secret for one user (H187).

============================ ==================================================================
``macos-keychain``           the login keychain of a Mac (``security``)
``windows-credentials``      the Credential Manager of Windows (its own functions, no program)
``secret-service``           the keyring of a Linux desktop: GNOME Keyring or KWallet (``secret-tool``)
``pass``                     the standard Unix password manager, for a Linux computer without a desktop
============================ ==================================================================

A secret is never an argument of a program, where every other program of this user could read it:
it goes in on standard input and comes back on standard output. What is kept here is the key of
the encrypted store (:mod:`agents.core.security.key_places`), one short line of plain characters.
"""

from __future__ import annotations

import os
import re
import sys
from typing import Any, Protocol

SERVICE = "nerva"
LABEL = "Nerva-stored-secrets"
#: A locked keychain may ask on the screen; a hub without one must not wait for ever.
WAIT_SECONDS = 20.0

_ITEM = re.compile(r"[0-9a-f]{16}")
_VALUE = re.compile(r"[A-Za-z0-9_=.-]{16,128}")
_ENVIRONMENT = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "XDG_RUNTIME_DIR", "XDG_DATA_HOME", "XDG_CONFIG_HOME",
                "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY", "GNUPGHOME", "GPG_TTY", "PASSWORD_STORE_DIR")


class KeychainError(Exception):
    """The keychain could not be used. The text says why and never holds a secret."""


class Keychain(Protocol):
    label: str

    def missing(self) -> str:
        """Why it cannot be used on this computer, or ""."""

    def put(self, item: str, value: str) -> None: ...

    def get(self, item: str) -> str | None:
        """The value, or None when it was not given: it is not there, or the keychain is locked."""

    def forget(self, item: str) -> None: ...


class _Program:
    """A keychain that is reached through a program of the system."""

    program = ""
    platforms: tuple[str, ...] = ()
    #: Exit codes that mean "no such item". Any other failure is a refusal.
    none = (1,)

    def __init__(self, label: str) -> None:
        self.label = label

    def _path(self) -> str | None:
        from .secret_sources.command import Adapter, find_program

        return find_program(Adapter(self.program, self.label, self.program, (), {}))

    def missing(self) -> str:
        if not sys.platform.startswith(self.platforms):
            return "it is not a part of this operating system"
        return "" if self._path() else f"the program {self.program} is not installed here"

    def _run(self, *argv: str, given: str = "") -> tuple[int, str]:
        from .secret_sources.command import run_bounded

        if why := self.missing():
            raise KeychainError(f"{self.label} cannot be used: {why}")
        env = {name: os.environ[name] for name in _ENVIRONMENT if name in os.environ}
        try:
            code, out = run_bounded([str(self._path()), *argv], env=env, stdin=given.encode(), timeout=WAIT_SECONDS)
        except TimeoutError:
            raise KeychainError(f"{self.label} did not answer within {WAIT_SECONDS:.0f} seconds. It may be locked, or "
                                "wait for an answer on the screen") from None
        except (OSError, ValueError) as exc:
            raise KeychainError(f"{self.label} could not be asked ({type(exc).__name__})") from None
        return code, out.decode("utf-8", "replace")

    def _asked(self, *argv: str) -> str | None:
        code, out = self._run(*argv)
        if code in self.none:
            return None
        if code:
            raise KeychainError(f"{self.label} refused to give the key (exit code {code}). It may be locked")
        return out.splitlines()[0].strip() if out.strip() else None

    def _told(self, *argv: str, given: str = "") -> None:
        code, _out = self._run(*argv, given=given)
        if code:
            raise KeychainError(f"{self.label} refused to keep the key (exit code {code}). It may be locked")


class _Mac(_Program):
    program, platforms, none = "security", ("darwin",), (44,)

    def put(self, item: str, value: str) -> None:
        # ``security -i`` reads its commands from standard input; as an argument the value would be in the process list.
        self._told("-i", given=f"add-generic-password -U -s {SERVICE} -a {item} -l {LABEL} -w {value}\n")

    def get(self, item: str) -> str | None:
        return self._asked("find-generic-password", "-s", SERVICE, "-a", item, "-w")

    def forget(self, item: str) -> None:
        self._run("delete-generic-password", "-s", SERVICE, "-a", item)


class _SecretService(_Program):
    program, platforms = "secret-tool", ("linux",)

    def put(self, item: str, value: str) -> None:
        self._told("store", f"--label={LABEL}", "service", SERVICE, "account", item, given=value)

    def get(self, item: str) -> str | None:
        return self._asked("lookup", "service", SERVICE, "account", item)

    def forget(self, item: str) -> None:
        self._run("clear", "service", SERVICE, "account", item)


class _Pass(_Program):
    program, platforms = "pass", ("linux", "darwin")

    def put(self, item: str, value: str) -> None:
        self._told("insert", "--multiline", "--force", f"{SERVICE}/{item}", given=value + "\n")

    def get(self, item: str) -> str | None:
        return self._asked("show", f"{SERVICE}/{item}")

    def forget(self, item: str) -> None:
        self._run("rm", "--force", f"{SERVICE}/{item}")


class _Windows:
    """The generic credentials of the user who runs the hub, on this computer only."""

    label = "the Credential Manager of Windows"
    _GENERIC, _THIS_COMPUTER, _NOT_FOUND = 1, 2, 1168

    def missing(self) -> str:
        return "" if sys.platform == "win32" else "it is not a part of this operating system"

    def _api(self) -> tuple[Any, Any, type]:
        import ctypes
        from ctypes import wintypes

        class Credential(ctypes.Structure):
            _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR),
                        ("Comment", wintypes.LPWSTR), ("LastWritten", wintypes.FILETIME),
                        ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
                        ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                        ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]

        if why := self.missing():
            raise KeychainError(f"{self.label} cannot be used: {why}")
        api = ctypes.WinDLL("advapi32", use_last_error=True)
        api.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
        api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(Credential))]
        api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        api.CredFree.argtypes, api.CredFree.restype = [ctypes.c_void_p], None
        return ctypes, api, Credential

    def _refused(self, code: int) -> KeychainError:
        return KeychainError(f"{self.label} refused (Windows error {code}). A task that runs while nobody is signed in "
                             "cannot reach it")

    def put(self, item: str, value: str) -> None:
        ctypes, api, credential = self._api()
        blob = value.encode("ascii")
        given = credential(Type=self._GENERIC, TargetName=f"{SERVICE}/{item}", Comment=LABEL, CredentialBlobSize=len(blob),
                           CredentialBlob=ctypes.cast(ctypes.create_string_buffer(blob, len(blob)), ctypes.POINTER(ctypes.c_char)),
                           Persist=self._THIS_COMPUTER, UserName=SERVICE)
        if not api.CredWriteW(ctypes.byref(given), 0):
            raise self._refused(ctypes.get_last_error())

    def get(self, item: str) -> str | None:
        ctypes, api, credential = self._api()
        found = ctypes.POINTER(credential)()
        if not api.CredReadW(f"{SERVICE}/{item}", self._GENERIC, 0, ctypes.byref(found)):
            code = ctypes.get_last_error()
            if code == self._NOT_FOUND:
                return None
            raise self._refused(code)
        try:
            return ctypes.string_at(found.contents.CredentialBlob, found.contents.CredentialBlobSize).decode("ascii", "replace")
        finally:
            api.CredFree(found)

    def forget(self, item: str) -> None:
        _ctypes, api, _credential = self._api()
        api.CredDeleteW(f"{SERVICE}/{item}", self._GENERIC, 0)


KEYCHAINS: dict[str, Keychain] = {
    "macos-keychain": _Mac("the login keychain of this Mac"),
    "windows-credentials": _Windows(),
    "secret-service": _SecretService("the keyring of this desktop session"),
    "pass": _Pass("the password store of pass"),
}


def here() -> dict[str, str]:
    """The keychains this computer could use: name -> why it cannot be used now, or ""."""
    return {name: chain.missing() for name, chain in KEYCHAINS.items()
            if "operating system" not in chain.missing()}


def label(name: str) -> str:
    return KEYCHAINS[name].label if name in KEYCHAINS else f"a keychain this version does not know ({name[:32]!r})"


def _chain(name: str, item: str) -> Keychain:
    if name not in KEYCHAINS or not _ITEM.fullmatch(item):
        raise KeychainError("the line that names the key's place in a keychain is damaged")
    return KEYCHAINS[name]


def put(name: str, item: str, value: str) -> None:
    """Keep *value*, and read it back: a keychain that cannot give it again is refused, and keeps nothing."""
    chain = _chain(name, item)
    if not _VALUE.fullmatch(value):
        raise KeychainError("this is not a key of the encrypted store")
    chain.put(item, value)
    if chain.get(item) != value:
        chain.forget(item)
        raise KeychainError(f"{chain.label} did not give the key back after taking it, so it is not used")


def get(name: str, item: str) -> str:
    chain = _chain(name, item)
    value = chain.get(item)
    if value is None:
        raise KeychainError(f"{chain.label} has no key for this data folder, or is locked")
    return value


def forget(name: str, item: str) -> None:
    _chain(name, item).forget(item)
