"""Private, in-memory map of links between notes in one local Obsidian vault."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import posixpath
import re
import sys
import threading
import unicodedata
from pathlib import Path
from urllib.parse import unquote

_spec = importlib.util.spec_from_file_location(
    "jarvis_os_local_map_vault_fs", Path(__file__).with_name("vault_fs.py")
)
vault_fs = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = vault_fs
_spec.loader.exec_module(vault_fs)

_lock = threading.RLock()
_cache = None
_MAX_NOTE_BYTES = 8 * 1024 * 1024
_wiki = re.compile(r"(?<!\\)!?\[\[([^\]\n]+)\]\]")
_markdown = re.compile(
    r"(?<!\\)!?\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|((?:[^()\n]|\([^()\n]*\))+))\s*\)"
)
_comment = re.compile(r"<!--.*?-->|%%.*?%%", re.S)
_html_code = re.compile(r"<(?:pre|code)\b[^>]*>.*?</(?:pre|code)\s*>", re.S | re.I)
_inline_code = re.compile(r"(`+).*?\1", re.S)
_attachments = {
    ".avif",
    ".canvas",
    ".csv",
    ".docx",
    ".gif",
    ".heic",
    ".jpeg",
    ".jpg",
    ".json",
    ".mov",
    ".mp3",
    ".mp4",
    ".pdf",
    ".png",
    ".pptx",
    ".svg",
    ".txt",
    ".wav",
    ".webm",
    ".webp",
    ".xlsx",
    ".zip",
}


def clear() -> None:
    """Forget the selected vault and all cached metadata and links."""
    global _cache
    with _lock:
        _cache = None


def _links(body: str) -> tuple[tuple[str, str], ...]:
    body = _html_code.sub("", _comment.sub("", body))
    lines, fence = [], None
    for line in body.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            run = marker.group(1)
            if fence is None:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and not line[marker.end() :].strip():
                fence = None
            continue
        if fence is None and not line.startswith(("    ", "\t")):
            lines.append(line)
    text = _inline_code.sub("", "\n".join(lines))
    found = set()
    for match in _wiki.finditer(text):
        found.add(
            ("wiki", match.group(1).split("|", 1)[0].split("#", 1)[0].split("^", 1)[0].strip())
        )
    for match in _markdown.finditer(text):
        target = (match.group(1) or match.group(2)).strip()
        target = re.sub(r'\s+["\'][^"\']*["\']$', "", target)
        decoded = unquote(target.split("#", 1)[0])
        if decoded.lower().endswith(".md") and not re.match(
            r"^[a-z][a-z\d+.-]*:|^//", decoded, re.I
        ):
            found.add(("markdown", target.split("#", 1)[0]))
    return tuple(sorted((kind, unquote(target)) for kind, target in found if target))


def _target(
    link: tuple[str, str],
    source: str,
    paths: dict[str, set[str]],
    stems: dict[str, set[str]],
    suffixes: dict[str, set[str]],
) -> str | None:
    kind, raw = link
    raw = unicodedata.normalize("NFC", raw)
    if not raw or ":" in raw or raw.startswith("//"):
        return None
    if kind == "markdown" and not raw.lower().endswith(".md"):
        return None
    raw = raw[:-3] if raw.lower().endswith(".md") else raw
    bare_title = kind == "wiki" and "/" not in raw
    suffix_candidate = (
        kind == "wiki"
        and "/" in raw
        and not raw.startswith("/")
        and all(part not in ("", ".", "..") for part in raw.split("/"))
    )
    if kind == "markdown" or raw.startswith(("./", "../")):
        raw = (
            posixpath.join(posixpath.dirname(source), raw)
            if not raw.startswith("/")
            else raw.lstrip("/")
        )
    else:
        raw = raw.lstrip("/")
    raw = posixpath.normpath(raw)
    if raw in ("", ".", "..") or raw.startswith("../"):
        return None
    if bare_title:
        candidates = stems.get(raw.casefold(), set())
        return next(iter(candidates)) if len(candidates) == 1 else None
    candidates = paths.get((raw + ".md").casefold(), set())
    if not candidates and suffix_candidate:
        candidates = suffixes.get(raw.casefold(), set())
    return next(iter(candidates)) if len(candidates) == 1 else None


def snapshot(root: Path, since: str = "") -> dict:
    """Return a deterministic local note graph; matching revisions omit the graph."""
    global _cache
    with _lock, vault_fs.VaultFs(root) as files:
        key = (os.path.realpath(root), files.root_identity())
        same_root = _cache is not None and _cache[0] == key
        previous = _cache[1] if same_root else {}
        current = {}

        def record_note(handle, entry, path, listed):
            # shortcut: POSIX uses mtime and size, use content hashes if timestamp-preserving edits matter.
            signature = (
                (listed.file_id, listed.change_ns, listed.mtime_ns, listed.size, listed.links)
                if listed is not None
                else (entry.mtime_ns, entry.size, entry.links)
            )
            if (
                (
                    listed is not None
                    and (entry.size != listed.size or entry.mtime_ns != listed.mtime_ns)
                )
                or entry.links != 1
                or entry.dataless
                or handle is None
                or entry.size > _MAX_NOTE_BYTES
            ):
                current[path] = (signature, (), True)
            elif (
                listed is None
                and path in previous
                and previous[path][0] == signature
                and not previous[path][2]
            ):
                current[path] = previous[path]
            else:
                try:
                    if listed is not None and listed.file_id:
                        opened_id = bytes.fromhex(files._api.identity(handle)[1])[:8]
                        if int.from_bytes(opened_id, "little", signed=True) != listed.file_id:
                            raise OSError("note changed during read")
                    data = files._api.read(handle, entry.size + 1)
                    if len(data) != entry.size:
                        raise OSError("note changed during read")
                    current[path] = (signature, _links(data.decode("utf-8-sig")), False)
                except (OSError, UnicodeError):
                    current[path] = (signature, (), True)

        # Directory listings are pinned; unchanged Windows notes need no per-file open.
        def visit(folder, prefix):
            windows_listing = hasattr(files._api, "list_entries")
            listed_entries = (
                files._api.list_entries(folder, with_identity=True)
                if windows_listing
                else [(name, None) for name in sorted(files._api.list_names(folder))]
            )
            for name, listed in listed_entries:
                if name.startswith("."):
                    continue
                if windows_listing and listed is None:
                    continue  # reparse point
                parts = prefix + (name,)
                path = "/".join(parts)
                is_note = name.lower().endswith(".md")
                if listed is not None and not listed.is_dir and not is_note:
                    continue
                try:
                    vault_fs.check_name(name)
                    if listed is not None and not listed.is_dir:
                        if listed.file_id and listed.change_ns:
                            signature = (
                                listed.file_id,
                                listed.change_ns,
                                listed.mtime_ns,
                                listed.size,
                                listed.links,
                            )
                            if listed.links != 1:
                                current[path] = (signature, (), True)
                                continue
                            if (
                                path in previous
                                and previous[path][0] == signature
                                and not previous[path][2]
                            ):
                                current[path] = previous[path]
                                continue
                        handle, entry = files._api.open_child(folder, name)
                        try:
                            if not entry.is_dir:
                                record_note(handle, entry, path, listed)
                        finally:
                            if handle is not None:
                                files._api.close(handle)
                        continue
                    handle, entry = files._api.open_child(folder, name)
                except vault_fs.UnsafePath:
                    continue
                except OSError:
                    if is_note:
                        current[path] = (None, (), True)
                    continue
                try:
                    if entry.is_dir:
                        visit(handle, parts)
                    elif is_note:
                        record_note(handle, entry, path, None)
                finally:
                    if handle is not None:
                        files._api.close(handle)

        visit(files._root, ())
        if same_root and current == previous:
            revision, result = _cache[2:]
            return {"revision": revision, "unchanged": True} if since == revision else dict(result)
        notes = sorted(current)
        paths = {}
        stems, suffixes = {}, {}
        for path in notes:
            paths.setdefault(unicodedata.normalize("NFC", path).casefold(), set()).add(path)
            stems.setdefault(
                unicodedata.normalize("NFC", posixpath.basename(path[:-3])).casefold(), set()
            ).add(path)
            folders = unicodedata.normalize("NFC", path[:-3]).split("/")
            for start in range(1, len(folders) - 1):
                suffixes.setdefault("/".join(folders[start:]).casefold(), set()).add(path)
        indexes = {path: i for i, path in enumerate(notes)}
        edges, unresolved = set(), 0
        for source, (_signature, links, unreadable) in current.items():
            if unreadable:
                continue
            for link in links:
                target = _target(link, source, paths, stems, suffixes)
                if target is None:
                    if (
                        link[0] != "wiki"
                        or posixpath.splitext(link[1].split("#", 1)[0].lower())[1]
                        not in _attachments
                    ):
                        unresolved += 1
                elif target != source:
                    edges.add((indexes[source], indexes[target]))
        digest = hashlib.sha256()
        digest.update(repr((key[1], tuple((p, current[p]) for p in notes))).encode("utf-8"))
        revision = digest.hexdigest()[:20]
        result = {
            "revision": revision,
            "unchanged": False,
            "notes": notes,
            "edges": [list(edge) for edge in sorted(edges)],
            "unreadable": sum(row[2] for row in current.values()),
            "unresolved": unresolved,
        }
        _cache = (key, current, revision, result)
        if since == revision:
            return {"revision": revision, "unchanged": True}
        return dict(result)
