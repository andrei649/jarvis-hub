"""H211 - what a UI plugin is: one manifest and the static files it lists.

A plugin is **data for a browser frame**. The hub never runs any of it, and there is no HTML file
in a package: the hub writes the page itself (:mod:`.frame`), so the first script in the frame is
always Nerva's and every script that runs is one the manifest names.

``nerva-ui.json``::

    {"manifest_version": 1, "id": "word-count", "name": "Word count", "version": "1.0.0",
     "description": "Counts the words you paste.",
     "scripts": ["main.js"], "styles": ["style.css"], "assets": ["logo.png"],
     "areas": ["panel"], "reads": ["theme", "language"], "actions": ["navigate"]}

What a plugin may ask for is a closed list (:data:`READS`, :data:`ACTIONS`). Each entry is a fact
or an act that is harmless when it is misused, because a page of someone else's making gets it.
Chats, memory, files, settings, decisions and the tools of the hub are not on it.

The **digest** of a package covers the bytes of the manifest and of every file. The review, the
card, the store and the frame all name it, so what the owner read is what runs.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass

from agents.core.security.quarantine import unseen_characters
from agents.core.skills.taps import valid_path

MANIFEST = "nerva-ui.json"
MANIFEST_VERSION = 1
MAX_FILES = 64
MAX_FILE_BYTES = 512 * 1024
MAX_MANIFEST_BYTES = 32 * 1024
MAX_PACKAGE_BYTES = 2 * 1024 * 1024
MAX_PATH_CHARS = 100
MAX_SCRIPTS = 16
MAX_STYLES = 8

AREAS = ("panel",)
#: What a plugin may read, and the sentence the owner reads about it.
READS = {
    "theme": "the colours and the light or dark look of this page",
    "language": "the language of this page",
    "hub.status": "whether the hub is ready, and how many agents it has",
    "chats.today": "how many chats were used in the last 24 hours, as a number only",
}
#: What a plugin may ask Nerva to do.
ACTIONS = {"navigate": "ask you to open another page of Nerva; you answer each time"}

MEDIA_TYPES = {
    ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif",
}
TEXT_SUFFIXES = frozenset({".js", ".css", ".svg"})
ASSET_SUFFIXES = frozenset(MEDIA_TYPES) - {".js", ".css"}

PLUGIN_ID = re.compile(r"[a-z][a-z0-9-]{1,39}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})(?:-[A-Za-z0-9.-]{1,24})?\Z")
_KEYS = {"manifest_version", "id", "name", "version", "description", "scripts", "styles", "assets", "areas", "reads",
         "actions"}
_REQUIRED = {"manifest_version", "id", "name", "version", "scripts", "areas"}
#: A line longer than this is not read by a person.
_LONG_LINE = 1000


class PluginRefused(ValueError):
    """A bounded refusal: a code, and a sentence of ours that says what to do."""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(code)


@dataclass(frozen=True)
class Manifest:
    id: str
    name: str
    version: str
    description: str
    scripts: tuple[str, ...]
    styles: tuple[str, ...]
    assets: tuple[str, ...]
    reads: tuple[str, ...]
    actions: tuple[str, ...]

    @property
    def paths(self) -> tuple[str, ...]:
        return (*self.scripts, *self.styles, *self.assets)


@dataclass(frozen=True)
class Package:
    manifest: Manifest
    raw_manifest: bytes
    files: dict[str, bytes]
    digest: str


def suffix(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return "." + name.rsplit(".", 1)[-1] if "." in name else ""


def _refuse(detail: str) -> PluginRefused:
    return PluginRefused("invalid_manifest", f"{MANIFEST}: {detail}")


def _text(value: object, name: str, limit: int, *, empty: bool = False) -> str:
    """One visible line. A character a reader cannot see could make a name read as another one."""
    if not isinstance(value, str) or len(value) > limit or value != value.strip() or (not value and not empty):
        raise _refuse(f"{name} must be one line of 1 to {limit} characters")
    if unseen_characters(value) or set(value) & {"\n", "\t"}:
        raise _refuse(f"{name} has a control or invisible character")
    return value


def _names(data: dict, key: str, known, limit: int) -> tuple[str, ...]:
    value = data.get(key, [])
    if not isinstance(value, list) or len(value) > limit or not all(isinstance(v, str) for v in value):
        raise _refuse(f"{key} must be a list of at most {limit} names")
    if len(set(value)) != len(value):
        raise _refuse(f"{key} names one entry twice")
    if known is not None:
        for item in value:
            if item not in known:
                raise _refuse(f"{key} may only name: {', '.join(known)}")
    return tuple(value)


def _paths(data: dict, key: str, suffixes, limit: int) -> tuple[str, ...]:
    found = _names(data, key, None, limit)
    for path in found:
        if len(path) > MAX_PATH_CHARS or not valid_path(path):
            raise _refuse(f"{key} has a path that is not a plain relative file name")
        if suffix(path) not in suffixes:
            raise _refuse(f"{key} may only hold {', '.join(sorted(suffixes))} files")
    return found


def _once(pairs: list[tuple[str, object]]) -> dict:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("a key is there twice")
    return data


def parse_manifest(raw: bytes) -> Manifest:
    if len(raw) > MAX_MANIFEST_BYTES:
        raise _refuse(f"it is larger than {MAX_MANIFEST_BYTES // 1024} KiB")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_once)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise _refuse("it is not JSON, or has a key twice") from exc
    if not isinstance(data, dict):
        raise _refuse("it must be an object")
    if unknown := sorted(set(data) - _KEYS):
        raise _refuse(f"unknown key {ascii(unknown[0])[:60]}")
    if missing := sorted(_REQUIRED - set(data)):
        raise _refuse(f"{missing[0]} is missing")
    if data["manifest_version"] != MANIFEST_VERSION or isinstance(data["manifest_version"], bool):
        raise _refuse(f"manifest_version must be {MANIFEST_VERSION}")
    if not isinstance(data["id"], str) or not PLUGIN_ID.fullmatch(data["id"]):
        raise _refuse("id must be 2 to 40 small letters, digits and hyphens, and begin with a letter")
    if not isinstance(data["version"], str) or not _VERSION.fullmatch(data["version"]):
        raise _refuse("version must look like 1.2.3")
    if _names(data, "areas", AREAS, len(AREAS)) != AREAS:
        raise _refuse('areas must be ["panel"], the one place a plugin is shown')
    manifest = Manifest(
        id=data["id"], name=_text(data["name"], "name", 60), version=data["version"],
        description=_text(data.get("description", ""), "description", 300, empty=True),
        scripts=_paths(data, "scripts", {".js"}, MAX_SCRIPTS), styles=_paths(data, "styles", {".css"}, MAX_STYLES),
        assets=_paths(data, "assets", ASSET_SUFFIXES, MAX_FILES),
        reads=_names(data, "reads", READS, len(READS)), actions=_names(data, "actions", ACTIONS, len(ACTIONS)))
    if not manifest.scripts:
        raise _refuse("scripts must name at least one .js file")
    if len(manifest.paths) > MAX_FILES:
        raise PluginRefused("too_large", f"a plugin holds at most {MAX_FILES} files")
    if len({path.casefold() for path in manifest.paths}) != len(manifest.paths):
        raise _refuse("one file is named twice")
    return manifest


def digest_of(raw_manifest: bytes, files: dict[str, bytes]) -> str:
    rows = [[path, hashlib.sha256(files[path]).hexdigest(), len(files[path])] for path in sorted(files)]
    body = json.dumps({"format": "nerva-ui-package/1", "manifest": hashlib.sha256(raw_manifest).hexdigest(),
                       "files": rows}, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def build(raw_manifest: bytes, files: dict[str, bytes]) -> Package:
    """The checked package. ``files`` has to be exactly what the manifest lists."""
    manifest = parse_manifest(raw_manifest)
    if set(files) != set(manifest.paths):
        raise PluginRefused("package_changed", "the files are not the ones the manifest lists")
    if sum(map(len, files.values())) > MAX_PACKAGE_BYTES:
        raise PluginRefused("too_large", f"a plugin holds at most {MAX_PACKAGE_BYTES // (1024 * 1024)} MiB")
    for path, data in files.items():
        if len(data) > MAX_FILE_BYTES:
            raise PluginRefused("too_large", f"{path} is larger than {MAX_FILE_BYTES // 1024} KiB")
        if suffix(path) in TEXT_SUFFIXES:
            try:
                data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise PluginRefused("not_text", f"{path} is not UTF-8 text, so it cannot be reviewed") from exc
    return Package(manifest, raw_manifest, dict(files), digest_of(raw_manifest, files))


def shown(text: str) -> tuple[str, list[str]]:
    """``text`` as a reviewer has to see it, and what makes it hard to review.

    A character that no screen draws, or that turns the direction of a line, is written out: in code it
    can be a name of its own, or make one name look like another. The mark that colours an emoji stays,
    behind an emoji. A letter that only looks like another alphabet's is not found here."""
    text = text.replace("\r\n", "\n")
    unseen, out, hidden, before = unseen_characters(text) | {"\ufe0f"}, [], 0, ""
    for ch in text:
        if ch in unseen and not (ch == "\ufe0f" and before and unicodedata.category(before) == "So"):
            hidden += 1
            out.append(f"\\u{{{ord(ch):x}}}")
        else:
            out.append(ch)
        before = ch
    notes = []
    if hidden:
        notes.append("hidden_characters")
    if any(len(line) > _LONG_LINE for line in text.splitlines()):
        notes.append("long_lines")
    return "".join(out), notes


__all__ = ["ACTIONS", "AREAS", "DIGEST", "MANIFEST", "MAX_FILES", "MAX_FILE_BYTES", "MAX_MANIFEST_BYTES",
           "MAX_PACKAGE_BYTES", "MEDIA_TYPES", "PLUGIN_ID", "READS", "TEXT_SUFFIXES", "Manifest", "Package",
           "PluginRefused", "build", "digest_of", "parse_manifest", "shown", "suffix"]
