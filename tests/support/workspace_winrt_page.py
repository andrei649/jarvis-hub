"""The built-in Windows reader with its two system calls replaced, for tests on any system.

PowerShell is not started: each page answers with the cells given for it, at the size the
product asked for. Everything after that answer is the product's own code.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

#: JSON list with the readings of each page; the last reading of a page also answers later passes.
PAGES_ENV = "NERVA_TEST_WINRT_PAGES"
PAGE_WIDTH = 2480


def answer(cells: list[dict], scale: float) -> str:
    """What the PowerShell reader prints: A4 is 793 units wide at 96 dpi, and words come column by column."""
    ratio = 793 * scale / PAGE_WIDTH
    lines = [{"text": c["text"], **{key: c[key] * ratio for key in ("x", "right", "y", "h")}} for c in cells]
    return json.dumps({"text": " ".join(c["text"] for c in cells), "lines": lines, "width": PAGE_WIDTH * ratio})


def install(patch=setattr, root: Path | None = None) -> None:
    from agents.core.workspace import extract, win_job_process

    asked: dict[int, int] = {}

    def run(command, **_kwargs):
        index, scale = int(command[-3]), float(command[-2])
        readings = json.loads(os.environ[PAGES_ENV])[index]
        cells = readings[min(asked.get(index, 0), len(readings) - 1)]
        asked[index] = asked.get(index, 0) + 1
        return SimpleNamespace(returncode=0, stdout=answer(cells, scale), stderr="")

    root = root or Path(os.environ["TMPDIR"])
    program = root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    program.parent.mkdir(parents=True, exist_ok=True)
    program.touch()
    env_str = extract.env_str
    patch(extract, "env_str", lambda name, *rest: str(root) if name == "SYSTEMROOT" else env_str(name, *rest))
    patch(extract, "sys", SimpleNamespace(platform="win32"))
    patch(win_job_process, "in_owned_child", lambda: True)
    patch(extract, "subprocess", SimpleNamespace(run=run, DEVNULL=-3, TimeoutExpired=TimeoutError))
    patch(extract, "_ocr_engine", extract._winrt_ocr_engine)
