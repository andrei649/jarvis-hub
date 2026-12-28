"""Start the real hub for the terminal trial (``playwright.terminal.config.ts``).

It is the smoke lane's hub (``smoke_hub.py``: an empty home, no keys, no way out of the machine) with the
terminal of this computer switched on for one empty folder, which holds a program that reports its size, counts
and answers what is typed.

Usage (from the repository root): ``python frontend/e2e/support/terminal_hub.py <port>``
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from smoke_hub import RUN_PREFIX, OneAnswer, hub_environment, remove_old_runs
from workspace_hub import REPO, run_hub

PROGRAM = '''
import os, sys, threading, time
print("\\x1b[32mstarted\\x1b[0m", os.getpid(), flush=True)
def count():
    n, size = 0, None
    while True:
        now = os.get_terminal_size(1)
        if now != size:
            size = now
            print("size %dx%d" % size, flush=True)
        n += 1
        print("tick", n, flush=True)
        time.sleep(0.3)
threading.Thread(target=count, daemon=True).start()
for line in sys.stdin:
    print("heard", line.strip(), flush=True)
'''


def main(argv: list[str]) -> int:
    results = REPO / "frontend" / "e2e" / ".results"
    results.mkdir(parents=True, exist_ok=True)
    log = results / "terminal-hub.log"
    log.unlink(missing_ok=True)
    remove_old_runs()
    with OneAnswer() as model, tempfile.TemporaryDirectory(prefix=RUN_PREFIX, ignore_cleanup_errors=True) as run_dir:
        folder = Path(run_dir) / "project"
        folder.mkdir()
        (folder / "ticker.py").write_text(PROGRAM, encoding="utf-8")
        env = {**hub_environment(Path(run_dir), port=int(argv[0]), model_url=model.url), "JARVIS_ACTION_KERNEL": "1",
               "JARVIS_TERMINAL_TARGETS": "1", "JARVIS_TERMINAL_LOCAL_HOST": "1", "JARVIS_TERMINAL_LOCAL_ROOTS": str(folder)}
        return run_hub(env, log, "terminal_hub.py")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
