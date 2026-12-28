"""Start the real hub for the screen trial (``playwright.media-screen.config.ts``, H535).

It is the smoke lane's hub (``smoke_hub.py``: an empty home, no keys, no way out of the machine) with the
Media Director on, the screen driver, and a folder with two sounds and a picture.

Usage (from the repository root): ``python frontend/e2e/support/screen_hub.py <port>``
"""

from __future__ import annotations

import base64
import math
import struct
import sys
import tempfile
import wave
from pathlib import Path

from smoke_hub import RUN_PREFIX, OneAnswer, hub_environment, remove_old_runs
from workspace_hub import REPO, run_hub

#: One dark pixel, which the page stretches over the screen.
PICTURE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYGj4DwACBAGAH5qkzgAAAABJRU5ErkJggg==")


def tone(path: Path, seconds: int, hz: int, rate: int = 8000) -> None:
    with wave.open(str(path), "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(rate)
        sound.writeframes(b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * hz * n / rate)))
                                   for n in range(seconds * rate)))


def main(argv: list[str]) -> int:
    results = REPO / "frontend" / "e2e" / ".results"
    results.mkdir(parents=True, exist_ok=True)
    log = results / "screen-hub.log"
    log.unlink(missing_ok=True)
    remove_old_runs()
    with OneAnswer() as model, \
            tempfile.TemporaryDirectory(prefix=RUN_PREFIX, ignore_cleanup_errors=True) as run_dir:
        folder = Path(run_dir).resolve() / "media"
        folder.mkdir()
        tone(folder / "song.wav", 300, 220)
        tone(folder / "notice.wav", 2, 880)
        (folder / "plan.png").write_bytes(PICTURE)
        (folder / "broken.wav").write_bytes(b"RIFF but no sound at all")
        env = hub_environment(Path(run_dir), port=int(argv[0]), model_url=model.url)
        env.update({"JARVIS_MEDIA_DIRECTOR": "1", "JARVIS_ACTION_KERNEL": "1", "JARVIS_UNIFIED_ACTION_API": "1",
                    "JARVIS_MEDIA_DRIVERS": "browser_tab", "JARVIS_MEDIA_ROOTS": str(folder),
                    "JARVIS_MEDIA_CATALOG": "1"})
        # The trial asks for its folder by the name of a file only it holds.
        (results / "screen-hub-folder.txt").write_text(str(folder), encoding="utf-8")
        return run_hub(env, log, "screen_hub.py")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
