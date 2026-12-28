"""H211 - where a UI plugin is read from: a GitHub repository, or a folder on the hub's computer.

A repository is read at one exact commit. A branch or tag the owner names is looked up once, and
the commit it stood for is what the review, the card and the installed plugin show; the name is not
used again. Every request goes through the caller's fetcher, which asks the Action Kernel
(``plugin.egress``) and reaches GitHub's two hosts only. A file that the manifest does not list is
not fetched.

A folder is one placed in ``<data>/ui_plugins/folders/``: for a plugin you write yourself, or a hub
without internet. A link inside it is refused, so a plugin cannot carry another file of the computer.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from agents.core.skills.taps import Fetch, SourceMissing, TapRefused, valid_path, valid_repo

from . import store
from .package import (
    MANIFEST,
    MAX_FILE_BYTES,
    MAX_MANIFEST_BYTES,
    MAX_PACKAGE_BYTES,
    Package,
    PluginRefused,
    build,
    parse_manifest,
)

_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}\Z")
_FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_ADDRESS = re.compile(r"(?:https://)?github\.com/([^/\s]+)/([^/\s?#]+?)(?:\.git)?(?:/tree/([^/\s?#]+)(?:/([^\s?#]+?))?)?/?\Z")
#: What GitHub answers about one commit holds its whole change.
_MAX_COMMIT_ANSWER = 8 * 1024 * 1024
MAX_FOLDERS = 64


def parse_address(address: str) -> tuple[str, str, str]:
    """``(owner/repository, ref, folder)`` from ``owner/repository`` or an address on github.com."""
    text = address.strip()
    if valid_repo(text) and not text.lower().startswith("github.com/"):
        return text, "", ""
    match = _ADDRESS.fullmatch(text)
    if match is None or not valid_repo(f"{match[1]}/{match[2]}"):
        raise PluginRefused("invalid_repo", "give a repository on GitHub, as owner/repository or its https address")
    return f"{match[1]}/{match[2]}", match[3] or "", match[4] or ""


async def _get(fetch: Fetch, url: str, limit: int, missing: str) -> bytes:
    try:
        data = await fetch(url, limit)
    except SourceMissing as exc:
        raise PluginRefused("not_in_repository", missing) from exc
    except TapRefused as exc:
        if exc.code == "refresh_budget":
            raise PluginRefused("too_large", "the repository answered with more than a plugin may hold") from exc
        raise PluginRefused(exc.code, exc.detail or {
            "egress_denied": "the hub may not reach GitHub",
            "fetch_failed": "GitHub did not answer as expected; try again later"}.get(exc.code, "")) from exc
    if len(data) > limit:
        raise PluginRefused("too_large", "the repository answered with more than a plugin may hold")
    return bytes(data)


async def from_github(fetch: Fetch, address: str, ref: str = "", folder: str = "") -> tuple[Package, dict]:
    repo, named, inside = parse_address(address)
    ref, folder = ref.strip() or named or "HEAD", folder.strip().strip("/") or inside
    if not _REF.fullmatch(ref) or ".." in ref:
        raise PluginRefused("invalid_ref", "give a commit, a branch or a tag")
    if folder and not valid_path(folder):
        raise PluginRefused("invalid_path", "give a folder of the repository, without spaces, at most four levels deep")
    commit = ref
    if not _COMMIT.fullmatch(ref):
        answer = await _get(fetch, f"https://api.github.com/repos/{repo}/commits/{ref}", _MAX_COMMIT_ANSWER,
                            f"{repo} has no commit, branch or tag {ref} that the hub can read")
        try:
            commit = json.loads(answer)["sha"]
        except (ValueError, KeyError, TypeError) as exc:
            raise PluginRefused("fetch_failed", "GitHub did not answer as expected; try again later") from exc
        if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
            raise PluginRefused("fetch_failed", "GitHub did not answer as expected; try again later")
    base = f"https://raw.githubusercontent.com/{repo}/{commit}/" + (f"{folder}/" if folder else "")
    where = f"{repo} at {commit[:12]}"
    raw = await _get(fetch, base + MANIFEST, MAX_MANIFEST_BYTES, f"{where} has no {folder + '/' if folder else ''}{MANIFEST}")
    files: dict[str, bytes] = {}
    left = MAX_PACKAGE_BYTES
    for path in parse_manifest(raw).paths:
        files[path] = await _get(fetch, base + path, min(MAX_FILE_BYTES, left), f"{where} has no {path}, which {MANIFEST} lists")
        left -= len(files[path])
    return build(raw, files), {"kind": "github", "repo": repo, "commit": commit, "path": folder,
                               **({"ref": ref} if ref != commit else {})}


def folders_root() -> Path:
    return store.root() / "folders"


def folders() -> list[str]:
    try:
        return sorted(entry.name for entry in folders_root().iterdir()
                      if _FOLDER.fullmatch(entry.name) and entry.is_dir())[:MAX_FOLDERS]
    except OSError:
        return []


def _read_inside(base: Path, path: str, limit: int) -> bytes:
    """One file below ``base``. ``base`` is resolved, so a link at any level makes the two differ."""
    target = base.joinpath(*path.split("/"))
    try:
        if target.resolve(strict=True) != target or not target.is_file():
            raise PluginRefused("link_refused", f"{path} is a link or not a plain file")
        with target.open("rb") as held:
            data = held.read(limit + 1)
    except (OSError, RuntimeError) as exc:
        raise PluginRefused("not_in_folder", f"the folder has no readable {path}") from exc
    if len(data) > limit:
        raise PluginRefused("too_large", f"{path} is larger than {limit // 1024} KiB")
    return data


def from_folder(name: str) -> tuple[Package, dict]:
    if not _FOLDER.fullmatch(name):
        raise PluginRefused("invalid_path", "give the name of a folder below ui_plugins/folders in the data folder")
    try:
        top = folders_root().resolve(strict=True)
        base = (top / name).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise PluginRefused("not_in_folder", f"there is no folder {name} in {folders_root()}") from exc
    if base != top / name:
        raise PluginRefused("link_refused", f"{name} is a link")
    raw = _read_inside(base, MANIFEST, MAX_MANIFEST_BYTES)
    return (build(raw, {path: _read_inside(base, path, MAX_FILE_BYTES) for path in parse_manifest(raw).paths}),
            {"kind": "folder", "folder": name})


__all__ = ["folders", "folders_root", "from_folder", "from_github", "parse_address"]
