"""Start the real hub for the voice trial (``playwright.voice.config.ts``).

It is the smoke lane's hub (``smoke_hub.py``: an empty home, no keys, no way out of the machine) with a
model that writes slowly, a few words at a time, as a local model on a small computer does: the trial
listens to an answer that is not finished and talks over it.

Usage (from the repository root): ``python frontend/e2e/support/voice_hub.py <port>``
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from smoke_hub import RUN_PREFIX, OneAnswer, hub_environment, remove_old_runs
from workspace_hub import REPO, run_hub

#: Said slowly enough to last half a minute; ``e2e/voice-barge.spec.ts`` knows its first sentence.
ANSWER = "The harbour opened in the year of the long winter. " + " ".join(
    f"Pier number {number} was built after that, for boats that carried timber and salt." for number in range(2, 14))
SHORT_ANSWER = "Only pier two is still in use."


class SlowAnswer(OneAnswer):
    def reply(self, system: str, prompt: str) -> str:
        return SHORT_ANSWER if "only the last one" in prompt else ANSWER


def main(argv: list[str]) -> int:
    results = REPO / "frontend" / "e2e" / ".results"
    results.mkdir(parents=True, exist_ok=True)
    log = results / "voice-hub.log"
    log.unlink(missing_ok=True)
    remove_old_runs()
    with SlowAnswer(token_delay=0.15) as model, \
            tempfile.TemporaryDirectory(prefix=RUN_PREFIX, ignore_cleanup_errors=True) as run_dir:
        return run_hub(hub_environment(Path(run_dir), port=int(argv[0]), model_url=model.url), log, "voice_hub.py")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
