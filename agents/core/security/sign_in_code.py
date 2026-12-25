"""One-time codes that sign another device in as the owner (H159).

A signed-in owner asks for a code and types it on the other device, so the owner secret, which
lasts for years, never has to be entered or kept there. A code is ten characters without the
letters people misread, works once and for :data:`CODE_SECONDS`, and opens a session that stands
on the same owner credential as the one that asked: when that credential is rotated or revoked,
the code and the session end with it. The session expires no later than the asking one would
have; it does not end when that one signs out.

Codes live in memory only, as SHA-256 digests: a restart ends them all. At most
:data:`MAX_WAITING` wait at a time; the oldest makes room. Wrong codes are counted by the
sign-in throttle (``browser_session.reserve_attempt``), like wrong owner secrets.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from dataclasses import dataclass

CODE_SECONDS = 300
CODE_LENGTH = 10
MAX_WAITING = 8
#: Digits and capitals without I, L, O and U; the first three are read as the digits they look like.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_MISREAD = str.maketrans({"I": "1", "L": "1", "O": "0", "-": None, " ": None})


@dataclass(frozen=True)
class Grant:
    cred_hash: str                 #: the owner credential the new session stands on
    session: str                   #: the browser session that asked, "" for a header token
    session_expires: float | None  #: when that session ends, whatever happens
    expires_at: float


def normalize(text: str) -> str:
    """The code as it was issued, however it was typed; "" when it cannot be one."""
    if len(text) > 64:
        return ""
    code = text.upper().translate(_MISREAD)
    return code if len(code) == CODE_LENGTH and all(c in _ALPHABET for c in code) else ""


def _digest(code: str) -> str:
    return hashlib.sha256(code.encode("ascii")).hexdigest()


class SignInCodes:
    def __init__(self) -> None:
        self.clock = time.monotonic
        self._lock = threading.Lock()
        self._waiting: dict[str, Grant] = {}     # digest -> grant, oldest first

    def __len__(self) -> int:
        return len(self._waiting)

    def _drop_expired(self) -> float:
        now = self.clock()
        self._waiting = {k: g for k, g in self._waiting.items() if g.expires_at > now}
        return now

    def issue(self, cred_hash: str, *, session: str = "", session_expires: float | None = None) -> str:
        code = "".join(secrets.choice(_ALPHABET) for _ in range(CODE_LENGTH))
        with self._lock:
            now = self._drop_expired()
            while len(self._waiting) >= MAX_WAITING:
                del self._waiting[next(iter(self._waiting))]
            self._waiting[_digest(code)] = Grant(cred_hash, session, session_expires, now + CODE_SECONDS)
        return f"{code[:5]}-{code[5:]}"

    def redeem(self, code: str) -> Grant | None:
        """What *code* (:func:`normalize`) stands for, taken out: a second call gets ``None``."""
        with self._lock:
            self._drop_expired()
            return self._waiting.pop(_digest(code), None)

    def drop(self, session: str | None = None) -> None:
        """Forget the codes that one browser session asked for, or every code."""
        with self._lock:
            self._waiting = {} if session is None else {
                k: g for k, g in self._waiting.items() if g.session != session}


_codes = SignInCodes()


def codes() -> SignInCodes:
    return _codes
