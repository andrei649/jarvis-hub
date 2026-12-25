"""Start the real hub in a throwaway profile: for ``approved-action``, a demo take or the README picture.

``scripts/hud_footage.mjs`` makes a new empty folder, names it in ``FOOTAGE_RUN_DIR``, and removes
it after the take. Everything this hub writes goes there: its data, its keys, its home folder, and
``nerva-footage/old-notes.txt``, the one file ``approved-action`` asks to delete. Nothing of the person who
films is read: no ``.env``, no settings, no provider keys, no vault, and none of the ``*.local.md``
personas and schedules this checkout may hold. A folder that already holds something is refused, so the
delete on film can only ever reach the file made here.

Nothing is mocked. This is ``serve.py`` with its own queue, worker, policy and audit log at their
default settings; only the profile is new. The addresses of the local model servers stay at their
defaults, so a machine that runs one films without the "no language model" line. The shot asks no
model for anything.

Usage (from the repository root): ``python frontend/e2e/support/footage_hub.py <port>``.
"""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from agents.core.local_profiles import SYSTEM_ENV  # noqa: E402

FOLDER = "nerva-footage"
NOTE = "old-notes.txt"


def prepare(run: Path) -> None:
    """Fill the new empty folder *run* with a profile and the file the shot deletes."""
    if not run.is_absolute() or not run.is_dir() or any(run.iterdir()):
        sys.exit("footage_hub.py: FOOTAGE_RUN_DIR must be the absolute path of a new, empty folder")
    for name in ("home", "keys", "user", "tmp", "vault", FOLDER):
        (run / name).mkdir()
    (run / FOLDER / NOTE).write_text("Notes from last spring\n", encoding="utf-8")
    # A profile's own persona or schedule wins over the checkout's, so each ``*.local.md`` here is
    # covered by the shipped file, or by an empty one where nothing is shipped.
    for own in (REPO / "agents").glob("*/*.local.md"):
        shipped = own.with_name(own.name.replace(".local.md", ".md"))
        covers = run / "user" / "souls" / ("" if own.parent.name == "_identity" else own.parent.name)
        covers.mkdir(parents=True, exist_ok=True)
        (covers / own.name).write_bytes(shipped.read_bytes() if shipped.is_file() else b"")


def environment(run: Path, port: int, environ: dict[str, str]) -> dict[str, str]:
    """What the operating system needs from *environ*, and every folder inside the profile in *run*."""
    env = {name: value for name, value in environ.items() if name.upper() in SYSTEM_ENV}
    env.update({
        "PYTHON_DOTENV_DISABLED": "1", "PYTHONUTF8": "1",
        "HOME": str(run / "user"), "USERPROFILE": str(run / "user"),
        "APPDATA": str(run / "user"), "LOCALAPPDATA": str(run / "user"),
        "TMPDIR": str(run / "tmp"), "TEMP": str(run / "tmp"), "TMP": str(run / "tmp"),
        "JARVIS_HOME": str(run / "home"), "JARVIS_USER_HOME": str(run / "user"),
        "JARVIS_KEY_DIR": str(run / "keys"), "JARVIS_OS_VAULT_PATH": str(run / "vault"),
        "JARVIS_HOST": "127.0.0.1", "JARVIS_PORT": str(port), "JARVIS_LOG_LEVEL": "warning",
        "JARVIS_LLM_WARMUP": "0", "JARVIS_STRICT_LOCAL": "1",
        "NERVA_FILE_BROWSER_DIRS": str(run / FOLDER),
    })
    return env


def main() -> None:
    port = int(sys.argv[1])
    run = Path(os.environ.get("FOOTAGE_RUN_DIR", ""))
    prepare(run)
    env = environment(run, port, dict(os.environ))
    os.environ.clear()
    os.environ.update(env)
    os.chdir(REPO)
    sys.argv = [str(REPO / "serve.py")]
    runpy.run_path(sys.argv[0], run_name="__main__")


if __name__ == "__main__":
    main()
