"""The names whose change waits for the next start of the hub (H268).

A name waits while what is stored differs from what this process uses. The value in use is
remembered at the first change of a name, so one that is put back stops waiting. Only a digest
with a key of this process is kept: some of the values are credentials.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable
from typing import Any

#: Not known: such a change waits, whatever was there before.
UNKNOWN: Any = object()


class Waits(set):
    """The waiting names. The caller holds its own lock."""

    def __init__(self) -> None:
        super().__init__()
        self._in_use: dict[str, bytes] = {}
        self._key = os.urandom(16)

    def _digest(self, value: Any) -> bytes:
        said = json.dumps(value, sort_keys=True, default=str).encode("utf-8", "backslashreplace")
        return hashlib.blake2b(said, key=self._key, digest_size=16).digest()

    def change(self, name: str, was: Any = UNKNOWN, now: Any = UNKNOWN) -> None:
        """*name* was changed from *was* to *now*, which only the next start would read."""
        if was is not UNKNOWN and name not in self:       # one that waits was changed before: *was* is not in use
            self._in_use.setdefault(name, self._digest(was))
        if now is not UNKNOWN and self._in_use.get(name) == self._digest(now):
            self.discard(name)
        else:
            self.add(name)

    def at_once(self, name: str, was: Any) -> None:
        """*name* was changed from *was* to what counts without a restart; what the start used stays
        known, because a change back to that counts at once too."""
        if name not in self:
            self._in_use.setdefault(name, self._digest(was))
        self.discard(name)

    def applied(self, names: Iterable[str]) -> None:
        """What *names* hold now is in use, without a restart."""
        for name in names:
            self.discard(name)
            self._in_use.pop(name, None)

    def clear(self) -> None:
        super().clear()
        self._in_use.clear()


__all__ = ["UNKNOWN", "Waits"]
