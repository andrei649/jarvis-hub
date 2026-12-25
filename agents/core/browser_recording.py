"""The video of one approved browser run: where the recorder is, and the files it leaves.

Playwright films a page with its own ffmpeg program, which is not part of Chrome and not
part of the Python package. This module only looks for that program where Playwright looks;
nothing here, and nothing Playwright does while it records, downloads it.

A finished video is one private file in ``browser_recordings/`` in the data folder. The
agent's file tools refuse that folder; the owner's routes list, open and delete its files.
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import logging
import os
import re
import secrets
import stat
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from .env_config import env_str
from .paths import data_path
from .persistence.private_file import harden_private_file

logger = logging.getLogger('jarvis.browser.recording')

FOLDER = 'browser_recordings'
# The recorder writes in blocks of up to about 5 MB, so it is stopped before the limit;
# a file that is over the limit all the same is not kept.
MAX_RECORDING_BYTES = 32_000_000
STOP_RECORDING_BYTES = 24_000_000
MAX_RECORDINGS = 20
_NAME = re.compile(r'run-[0-9]{1,18}-[0-9a-f]{8}\.webm')
_PART = '.part'
_STALE_PART_SECONDS = 3600

TITLE = 'Run approved browser plan and record it as a video'
PRIVACY_NOTE = (
    'The video shows everything the visited pages display, such as names, messages and text '
    'typed into them. It stays on this computer, not encrypted and at most 32 MB, until you '
    'delete it. A backup made before that keeps a copy.')

INSTALL_COMMAND = 'python -m playwright install ffmpeg'
DETAILS = {
    'browser_recording_ffmpeg_missing': (
        "Playwright's video recorder (ffmpeg) is not installed and Nerva does not download it. "
        f"Run '{INSTALL_COMMAND}' in the hub's Python environment, or ask again without a video."),
    'browser_recordings_full': (
        f'{MAX_RECORDINGS} browser videos are kept already. Delete one under Browser recordings '
        'in the Operator panel, or ask again without a video.'),
    'browser_recording_one_run_only': (
        'Only a one-shot browser run can be recorded, not a session. Ask for the steps as one run.'),
}


def _playwright_package() -> Path | None:
    try:
        spec = importlib.util.find_spec('playwright')
    except (ImportError, ValueError):
        return None
    return Path(spec.origin).parent if spec is not None and spec.origin else None


def _browsers_folder(package: Path) -> Path:
    """Playwright's own rule for where its programs are (registry/index.ts)."""
    chosen = env_str('PLAYWRIGHT_BROWSERS_PATH')
    if chosen == '0':
        return package / 'driver' / 'package' / '.local-browsers'
    if chosen:
        return Path(env_str('INIT_CWD') or Path.cwd()) / chosen
    if sys.platform == 'win32':
        cache = env_str('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local'
    elif sys.platform == 'darwin':
        cache = Path.home() / 'Library' / 'Caches'
    else:
        cache = env_str('XDG_CACHE_HOME') or Path.home() / '.cache'
    return Path(cache) / 'ms-playwright'


def recorder_path() -> Path | None:
    """The ffmpeg program this Playwright starts, whether or not it is there; None without Playwright."""
    package = _playwright_package()
    if package is None:
        return None
    try:
        listed = json.loads((package / 'driver' / 'package' / 'browsers.json').read_text(encoding='utf-8'))
        revision = next(str(item['revision']) for item in listed['browsers'] if item['name'] == 'ffmpeg')
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return None
    program = {'win32': 'ffmpeg-win64.exe', 'darwin': 'ffmpeg-mac'}.get(sys.platform, 'ffmpeg-linux')
    return _browsers_folder(package) / f'ffmpeg-{revision}' / program


def unavailable_reason() -> str:
    """Why the next run cannot be recorded, or an empty string."""
    program = recorder_path()
    if program is None or not program.is_file():
        return 'browser_recording_ffmpeg_missing'
    if len(recordings()) >= MAX_RECORDINGS:
        return 'browser_recordings_full'
    return ''


def _folder() -> Path:
    return data_path(FOLDER)


def recordings() -> list[dict]:
    """The finished videos, newest first."""
    rows = []
    try:
        entries = list(_folder().iterdir())
    except FileNotFoundError:
        return []
    for path in entries:
        if _NAME.fullmatch(path.name) is None:
            continue
        with contextlib.suppress(FileNotFoundError):
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                rows.append({'file': path.name, 'bytes': info.st_size,
                             'saved_at': datetime.fromtimestamp(info.st_mtime, UTC).isoformat()})
    return sorted(rows, key=lambda row: (row['saved_at'], row['file']), reverse=True)


def find(name: str) -> Path | None:
    """The finished video *name*; any other name, or a link, is not one."""
    if _NAME.fullmatch(name) is None:
        return None
    path = _folder() / name
    try:
        return path if stat.S_ISREG(path.lstat().st_mode) else None
    except FileNotFoundError:
        return None


def delete(name: str) -> bool:
    """Remove the finished video *name*. False when there is none; OSError when it stays."""
    path = find(name)
    if path is None:
        return False
    path.unlink()
    return True


def reserve(task_id: int) -> Path:
    """Where the recorder saves the video of *task_id* until it is accepted by :func:`keep`."""
    folder = _folder()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != 'nt':
        os.chmod(folder, 0o700)  # nosec B103  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
    for left in folder.glob(f'run-*{_PART}'):       # a hub that stopped while it was saving
        with contextlib.suppress(OSError):
            if time.time() - left.lstat().st_mtime > _STALE_PART_SECONDS:
                left.unlink()
    return folder / f'run-{int(task_id)}-{secrets.token_hex(4)}.webm{_PART}'


def keep(part: Path) -> dict:
    """Publish a saved video under its final name, or say why it is not kept."""
    try:
        size = part.stat().st_size
        if size > MAX_RECORDING_BYTES:
            return {'reason': 'browser_recording_too_large'}
        if size == 0:
            return {'reason': 'browser_recording_failed'}
        harden_private_file(part)
        name = part.name.removesuffix(_PART)
        os.replace(part, part.with_name(name))
        return {'file': f'{FOLDER}/{name}', 'bytes': size}
    except OSError:
        logger.warning('the video of a browser run could not be saved', exc_info=True)
        return {'reason': 'browser_recording_failed'}


def discard(part: Path) -> None:
    """Drop what :func:`keep` did not publish. A file still in use is removed by a later run."""
    with contextlib.suppress(OSError):
        part.unlink(missing_ok=True)
