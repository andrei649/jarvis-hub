"""A real hub in a disposable clone, for the browser trial of an old tab (SW-01).

``python runtime_mismatch_hub.py PORT`` makes one installation (tests/support/rehearsal_hub.py: a
clone of this checkout as it is on disk, a named profile, a fake model on loopback) and does what
the lines of its standard input say, one JSON answer for each:

* ``start``: the hub on 127.0.0.1:PORT, the same address each time, as a browser tab needs;
* ``update``: the clone changes on disk as an update of the checkout does, the hub is not told;
* ``stop``: the hub is asked to stop and has ended when the answer comes.

When its input closes, also because the spec was killed, the hub ends and the clone is removed,
with the temporary files of both.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

from tests.support.rehearsal_hub import RehearsalHub, rehearsal  # noqa: E402

SECONDS = 400.0   # for all of it; the spec's own limits are shorter
HASHED = re.compile(r"\b([\w-]+-[\w-]{8})(\.(?:js|css))\b", re.ASCII)


def entry(hub: RehearsalHub) -> str:
    page = (hub.checkout / "agents/web/v2/index.html").read_text(encoding="utf-8")
    found = re.search(r"assets/(index-[\w-]+\.js)", page)
    assert found, "the page names no entry"
    return found[1]


def update(hub: RehearsalHub) -> dict[str, str]:
    """Another build of the same interface, committed. Every file gets another name and the old ones
    are gone, as after ``vite build`` (``emptyOutDir``): a tab that still has the old names cannot
    fetch them any more."""
    built = hub.checkout / "agents/web/v2"
    renamed = {path.name: HASHED.sub(r"\1u\2", path.name) for path in (built / "assets").iterdir()}
    assert renamed[entry(hub)] != entry(hub)
    for path in [built / "index.html", *(built / "assets").iterdir()]:
        if path.suffix in (".html", ".js", ".css"):
            text = path.read_bytes().decode("utf-8")
            text = HASHED.sub(lambda name: renamed.get(name[0], name[0]), text)
            path.write_bytes(text.encode("utf-8"))
    for old, new in renamed.items():
        (built / "assets" / old).rename(built / "assets" / new)
    hub.git("add", "-A")
    hub.commit("an update of the checkout")
    return said(hub)


def said(hub: RehearsalHub) -> dict[str, str]:
    return {"entry": entry(hub), "revision": hub.git("rev-parse", "HEAD")[:12]}


def main() -> None:
    port = int(sys.argv[1])
    if not 1024 < port < 65536 or port == 8080:
        raise SystemExit("choose a separate loopback test port")
    with tempfile.TemporaryDirectory(prefix="nerva-runtime-mismatch-", ignore_cleanup_errors=True) as folder:
        # A hub that is ended at once leaves its own temporary folders: they go with this one.
        os.environ.update(dict.fromkeys(("TMPDIR", "TEMP", "TMP"), folder))
        serve(Path(folder), port)


def serve(folder: Path, port: int) -> None:
    with rehearsal(folder, seconds=SECONDS) as hub:
        for line in iter(sys.stdin.readline, ""):
            match line.strip():
                case "start":
                    hub.start(port=port)
                    answer = said(hub)
                case "update":
                    answer = update(hub)
                case "stop":
                    hub.stop()
                    answer = {}
                case other:
                    raise SystemExit(f"not a command of this trial: {other!r}")
            print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    main()
