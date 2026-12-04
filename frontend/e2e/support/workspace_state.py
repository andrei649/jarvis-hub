"""Atomic state updates shared by the Workspace browser test servers."""

import time
from pathlib import Path


def write_state(path: Path, state: str) -> None:
    partial = path.with_suffix(".tmp")
    partial.write_text(state, encoding="utf-8")
    # On Windows the polling reader can briefly prevent replacement of the old file.
    for attempt in range(11):
        try:
            partial.replace(path)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32) or attempt == 10:
                raise
            time.sleep(0.05)
