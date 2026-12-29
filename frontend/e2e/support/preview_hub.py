"""A real hub with one folder to show, for the browser trial of the preview (H216).

``python preview_hub.py PORT`` makes one installation (tests/support/rehearsal_hub.py: a clone of this checkout as it
is on disk, a named profile, a fake model on loopback) with a folder that holds a text and a picture, and does what
the lines of its standard input say, one JSON answer for each:

* ``start``: the hub on 127.0.0.1:PORT, the same address each time; the answer has the owner's token;
* ``kill``: the hub is ended at once, as a crash ends it;
* ``change``: the text in the folder is another one.

When its input closes, also because the spec was killed, the hub ends and the clone is removed.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

from tests.support.rehearsal_hub import rehearsal  # noqa: E402

SECONDS = 170.0   # for all of it; the spec's own limit is a little longer
#: One red pixel.
PICTURE = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg==")


def main() -> None:
    port = int(sys.argv[1])
    if not 1024 < port < 65536 or port == 8080:
        raise SystemExit("choose a separate loopback test port")
    with tempfile.TemporaryDirectory(prefix="nerva-preview-", ignore_cleanup_errors=True) as folder:
        os.environ.update(dict.fromkeys(("TMPDIR", "TEMP", "TMP"), folder))
        serve(Path(folder), port)


def serve(folder: Path, port: int) -> None:
    shown = folder / "household"
    shown.mkdir()
    (shown / "costs.txt").write_text("Water: 90\n", encoding="utf-8")
    (shown / "photo.png").write_bytes(PICTURE)
    with rehearsal(folder, seconds=SECONDS) as hub:
        with (hub.data / ".env").open("a", encoding="utf-8") as env:
            env.write(f"NERVA_FILE_BROWSER_DIRS={shown}\n")
        for line in iter(sys.stdin.readline, ""):
            answer: dict[str, str] = {}
            match line.strip():
                case "start":
                    hub.start(port=port)
                    answer = {"token": hub._token}
                case "kill":
                    hub.kill()
                case "change":
                    (shown / "costs.txt").write_text("Water: 120\n", encoding="utf-8")
                case other:
                    raise SystemExit(f"not a command of this trial: {other!r}")
            print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    main()
