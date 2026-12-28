"""RB-3 — the repository address has one home, and the files that cannot import it are listed.

Renaming the repository on GitHub is then: change ``agents/core/repository_address.py``, then the
files below. A new file that writes the address out fails here until it imports the constant or is
added with its reason.
"""

from pathlib import Path

from agents.core.repository_address import REPOSITORY, REPOSITORY_API, REPOSITORY_URL

REPO = Path(__file__).resolve().parent.parent

# What runs or ships and cannot import a Python constant.
WRITTEN_OUT = {
    "agents/core/repository_address.py": "the constant",
    "agents/web/brain.html": "a static page",
    "install.sh": "runs before Python is there",
    "INSTALL.bat": "runs before Python is there",
    "install.ps1": "runs before Python is there",
    "deploy/systemd/jarvis-hub.service": "a unit file",
    "deploy/systemd/jarvis-runtime.service": "a unit file",
}
ROOTS = ("agents", "apps", "deploy", "desktop", "frontend/src", "optional-skills", "scripts", "services", "skills",
         "training", ".github", "docker")
SKIPPED_DIRS = {"node_modules", "__pycache__", "target", "dist", ".venv", "vendor", "archive"}
SKIPPED_SUFFIXES = {".md", ".png", ".jpg", ".jpeg", ".webp", ".ico", ".icns", ".woff2", ".woff", ".gz", ".mp3", ".wav",
                    ".mp4", ".pdf", ".zip", ".db"}


def _files():
    yield from (path for path in REPO.iterdir()
                if path.is_file() and path.suffix not in SKIPPED_SUFFIXES and path.name != "project-status.json")
    pending = [REPO / root for root in ROOTS if (REPO / root).is_dir()]
    while pending:
        for path in pending.pop().iterdir():
            if path.is_dir():
                if path.name not in SKIPPED_DIRS and not path.is_symlink():
                    pending.append(path)
            elif path.suffix not in SKIPPED_SUFFIXES and path.is_file():
                yield path


def test_every_file_that_writes_the_address_out_is_on_the_list():
    needle = REPOSITORY.encode()
    found = {path.relative_to(REPO).as_posix() for path in _files() if needle in path.read_bytes()}
    assert found - set(WRITTEN_OUT) == set(), "import agents.core.repository_address, or add the file with its reason"
    assert set(WRITTEN_OUT) - found == set(), "no longer names the address: take it off the list"


def test_the_two_addresses_come_from_the_one_name():
    assert f"https://github.com/{REPOSITORY}" == REPOSITORY_URL
    assert f"https://api.github.com/repos/{REPOSITORY}" == REPOSITORY_API
