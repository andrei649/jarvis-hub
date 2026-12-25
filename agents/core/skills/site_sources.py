"""site_sources.py — skill sources that are no GitHub folder with a commit (H335).

Four kinds, each an adapter that reads one address through the caller's governed fetcher:

* ``well-known``: a website that lists its skills at ``/.well-known/agent-skills/index.json``
  (agentskills.io discovery 0.2, a digest per skill) or ``/.well-known/skills/index.json``
  (the files of each skill, no digests);
* ``url``: one SKILL.md at an https address, with the ``references/`` files its text names;
* ``skills.sh``: one skill skills.sh lists, read from its GitHub repository at the commit the
  default branch is at now;
* ``clawhub``: the latest published version of one ClawHub skill.

**The pin.** What a site serves at an address can change at any time, and a registry's version
is only its word. So the pin is content: the *snapshot* is the sha256 over the source's address
and, for every skill it offers, the address and sha256 of each file. The hub reads the source
once when the owner asks for it, and the approval card names that snapshot. From then on a
preview, an install and an update each take a file only when its sha256 is the approved one; a
source that serves something else is refused until the owner approves its new snapshot.

A registry is open to anyone who publishes there, so its skills are always ``community``.
Everything read here is untrusted data: names, paths and addresses are checked, descriptions
are cut to one line, and every request stays on the hosts of its kind (:func:`hosts_of`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

from . import taps
from .remote_pin import RemoteImportRefused, RemoteSkillPin
from .taps import Fetch, SourceMissing, TapRefused

WELL_KNOWN, URL, SKILLS_SH, CLAWHUB = "well-known", "url", "skills.sh", "clawhub"
KINDS = (WELL_KNOWN, URL, SKILLS_SH, CLAWHUB)
#: Open to anyone who publishes there: always the lowest trust.
REGISTRIES = (SKILLS_SH, CLAWHUB)
_INDEXES = ("/.well-known/agent-skills/index.json", "/.well-known/skills/index.json")
_GITHUB = ("api.github.com", "raw.githubusercontent.com")
MAX_ADDRESS = 300
#: How many files are asked for to find one: the SKILL.md in a repository that has the name
#: skills.sh lists, or the references a single SKILL.md names.
MAX_LOOKUPS = 40
#: One reading may take this long in all; a slow source is refused, not waited for.
READ_SECONDS = 180.0
MAX_FOUND = 50

_HOST = re.compile(r"(?=.{4,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]\Z")
_URL_PATH = re.compile(r"(?:/[A-Za-z0-9._~-]+)*/?\Z")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}\Z")
_DIGEST = re.compile(r"sha256:([0-9a-f]{64})\Z")
_SHA64 = re.compile(r"[0-9a-f]{64}\Z")
#: A supporting file a SKILL.md names, as Markdown or prose does.
_REFERENCE = re.compile(r"(?<![\w./-])(?:\./)?(references/[A-Za-z0-9][A-Za-z0-9._/-]{0,200}\.[A-Za-z0-9]{1,8})(?![\w/-])")


# ── addresses ───────────────────────────────────────────────────────────────────

def _checked_url(raw: object) -> str:
    """``raw`` as an https address that reads the same to a person and to the fetcher."""
    text = raw.strip() if isinstance(raw, str) else ""
    try:
        parts = urlsplit(text)
        plain = parts.scheme == "https" and parts.port is None and not (parts.query or parts.fragment or "@" in parts.netloc)
    except ValueError:
        plain = False
    if (not plain or len(text) > MAX_ADDRESS or text.endswith("?") or text.endswith("#")
            or not _HOST.fullmatch(parts.netloc.lower()) or not _URL_PATH.fullmatch(parts.path)
            or any(part in (".", "..") for part in parts.path.split("/"))):
        raise TapRefused("invalid_address", "give an https address with a public host name, without a port, a sign-in, "
                                            "a ? or a #")
    return f"https://{parts.netloc.lower()}{parts.path}"


def _registry_parts(kind: str, raw: object) -> list[str]:
    parts = (raw.strip().removeprefix("@") if isinstance(raw, str) else "").split("/")
    wanted, example = (3, "owner/repo/skill") if kind == SKILLS_SH else (2, "owner/skill")
    if len(parts) != wanted or not all(_NAME.fullmatch(part) and ".." not in part for part in parts):
        raise TapRefused("invalid_address", f"a {kind} skill is named {example}")
    return parts


def hosts_of(kind: str, origin: str) -> frozenset[str]:
    """The only hosts a request for this source may reach."""
    if kind == SKILLS_SH:
        return frozenset({"skills.sh", *_GITHUB})
    return frozenset({urlsplit(origin).hostname or ""})


def request_hosts(kind: str, address: object) -> frozenset[str]:
    """:func:`hosts_of` for an address as the owner typed it."""
    if kind == CLAWHUB:
        return frozenset({"clawhub.ai"})
    return hosts_of(kind, "" if kind == SKILLS_SH else _checked_url(address))


def search_hosts(registry: str) -> frozenset[str]:
    return frozenset({"skills.sh" if registry == SKILLS_SH else "clawhub.ai"})


def address_of(row: Mapping) -> str:
    """What the owner asked for when they added this source."""
    if row["kind"] in (WELL_KNOWN, URL):
        return row["origin"]
    parts = urlsplit(row["origin"]).path.strip("/").split("/")
    return "/".join(parts if row["kind"] == SKILLS_SH else (parts[0], parts[-1]))


def origin_ok(kind: str, origin: str) -> bool:
    """Whether ``origin`` is an address a reading of this kind could have recorded. A skill's own
    folder says where it came from, and any program can write there."""
    try:
        if kind in (WELL_KNOWN, URL):
            return _checked_url(origin) == origin
        parts = _registry_parts(kind, address_of({"kind": kind, "origin": origin}))
    except (TapRefused, ValueError):
        return False
    return origin == (f"https://skills.sh/{'/'.join(parts)}" if kind == SKILLS_SH else
                      f"https://clawhub.ai/{parts[0]}/skills/{parts[1]}")


def ident(kind: str, origin: str) -> str:
    """The id of the source: readable, and one for each kind and address."""
    parts = urlsplit(origin)
    said = (parts.hostname or "") if kind in (WELL_KNOWN, URL) else parts.path.strip("/")
    said = re.sub(r"[^a-z0-9._-]+", "-", said.lower()).lstrip("._-")[:80]
    mark = hashlib.sha256(f"{kind}\n{origin}".encode()).hexdigest()[:8]
    return f"{'site' if kind == WELL_KNOWN else kind}--{said}-{mark}"


# ── what was read ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Reading:
    """A source as it was served once."""

    kind: str
    #: The address the owner is asked to trust.
    origin: str
    index: list[dict]
    #: What the source calls this state: ``owner/repo@commit`` or a published version.
    version: str = ""
    truncated: bool = False
    snapshot: str = field(default="")

    def __post_init__(self) -> None:
        object.__setattr__(self, "snapshot", snapshot_of(self.kind, self.origin, self.version, self.index))


def snapshot_of(kind: str, origin: str, version: str, index: Iterable[Mapping]) -> str:
    """The pin: every byte an install could take, and where each file comes from."""
    skills = [[entry["slug"], [[path, entry["urls"][path], digest] for path, digest in _files(entry)]]
              for entry in index if not entry.get("refused")]
    return hashlib.sha256(json.dumps([kind, origin, version, sorted(skills)], separators=(",", ":"),
                                     ensure_ascii=True).encode("ascii")).hexdigest()


def _files(entry: Mapping) -> list[tuple[str, str]]:
    return [(entry["entry_path"], entry["content_sha256"]),
            *((ref["path"], ref["content_sha256"]) for ref in entry["references"])]


def row_ok(row: Mapping) -> bool:
    """A stored source still holds up: its list is the one its approved snapshot names, and
    every address in it is on a host of its kind."""
    kind, origin = row.get("kind"), row.get("origin")
    if (kind not in KINDS or not isinstance(origin, str) or row.get("id") != ident(kind, origin)
            or row.get("trust") not in taps.OWNER_TRUST or (kind in REGISTRIES and row["trust"] != "community")
            or not isinstance(row.get("index"), list)):
        return False
    try:
        hosts = hosts_of(kind, origin)
        for entry in row["index"]:
            if not entry.get("refused"):
                for path, _digest in _files(entry):
                    parts = urlsplit(entry["urls"][path])
                    if parts.scheme != "https" or parts.netloc not in hosts:
                        return False
        return snapshot_of(kind, origin, str(row.get("version") or ""), row["index"]) == row.get("snapshot")
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


@dataclass(frozen=True)
class SitePin:
    """The exact bytes of one skill of an approved source, for the one remote import
    (``importer``). ``repo`` and ``commit`` are what that code calls the source and its
    revision: here the address and the snapshot."""

    kind: str
    repo: str
    commit: str
    version: str
    entry_path: str
    content_sha256: str
    references: tuple[tuple[str, str], ...]
    urls: Mapping[str, str]

    def __post_init__(self) -> None:
        # The paths and digests obey the rules of every other pin.
        RemoteSkillPin("site/skill", "0" * 40, self.entry_path, self.content_sha256, self.references)
        if self.kind not in KINDS or not _SHA64.fullmatch(self.commit) or any(
                urlsplit(self.url_of(path)).netloc not in hosts_of(self.kind, self.repo)
                for path in (self.entry_path, *(path for path, _digest in self.references))):
            raise RemoteImportRefused("invalid_pin")

    def url_of(self, path: str) -> str:
        return self.urls.get(path, "")

    def identity(self) -> dict[str, str]:
        """What the install action and the skill's lock say about where it came from."""
        return {"source_origin": self.repo, "source_snapshot": self.commit,
                **({"source_version": self.version} if self.version else {})}


def pin_of(row: Mapping, entry: Mapping) -> SitePin:
    try:
        return SitePin(row["kind"], row["origin"], row["snapshot"], str(row.get("version") or ""), entry["entry_path"],
                       entry["content_sha256"], tuple(_files(entry)[1:]), dict(entry["urls"]))
    except RemoteImportRefused as exc:
        raise TapRefused("refused_entry", "invalid_index_entry") from exc


# ── reading ─────────────────────────────────────────────────────────────────────

class _Reader:
    """One reading: its fetcher, its byte budget and what each address answered."""

    def __init__(self, fetch: Fetch) -> None:
        self.fetch, self.budget = fetch, [taps.MAX_REFRESH_BYTES]
        self.seen: dict[str, bytes] = {}

    async def raw(self, url: str, limit: int = taps.MAX_FILE_BYTES) -> bytes:
        if url not in self.seen:
            self.seen[url] = await taps._fetch_checked(self.fetch, url, limit, self.budget)
        return self.seen[url]

    async def json(self, url: str) -> Any:
        try:
            return json.loads(await self.raw(url, taps.MAX_TREE_BYTES))
        except TapRefused:
            raise
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise TapRefused("bad_index", f"{urlsplit(url).hostname} did not answer with the list it should") from exc

    async def entry(self, slug: str, main: str, refs: Iterable[tuple[str, str]], *, code: bool = False,
                    declared: Mapping[str, str] | None = None) -> dict:
        """One validated entry, or a refusal row (never installable). ``refs`` are
        ``(path below the skill's folder, address)``; ``declared`` are the digests the source
        itself states, by path."""
        def refused(reason: str) -> dict:
            return {"slug": slug[:64], "refused": reason}

        refs, declared = sorted(refs), declared or {}
        if not taps._SLUG.fullmatch(slug):
            return refused("unsafe_name")
        if len(refs) > taps.MAX_REFERENCES:
            return refused("too_many_references")
        if not all(taps.valid_path(path, max_parts=8) and path.startswith("references/") for path, _url in refs):
            return refused("unsafe_path")
        folder, urls, rows = f"skills/{slug}", {}, []
        try:
            for path, url in [("SKILL.md", main), *refs]:
                body = await self.raw(url)
                digest = hashlib.sha256(body).hexdigest()
                if declared.get(path, digest) != digest:
                    return refused("digest_mismatch")
                if path == "SKILL.md":
                    about = taps.described(slug, body, carries_code=code)
                    if about.get("refused"):
                        return about
                urls[f"{folder}/{path}"] = url
                rows.append({"path": f"{folder}/{path}", "content_sha256": digest})
        except SourceMissing:
            return refused("not_served")
        return {**about, "entry_path": rows[0]["path"], "content_sha256": rows[0]["content_sha256"],
                "references": rows[1:], "urls": urls}


async def read(kind: str, address: object, fetch: Fetch) -> Reading:
    """The source at ``address`` as it is served now; :class:`TapRefused` when there is none
    or nothing in it can be installed."""
    adapter = {WELL_KNOWN: _well_known, URL: _single, SKILLS_SH: _skills_sh, CLAWHUB: _clawhub}.get(kind)
    if adapter is None:
        raise TapRefused("unknown_source_kind")
    try:
        async with asyncio.timeout(READ_SECONDS):
            reading = await adapter(_Reader(fetch), address)
    except TimeoutError as exc:
        raise TapRefused("fetch_failed", f"the source did not answer within {READ_SECONDS:.0f} seconds") from exc
    if not any(not entry.get("refused") for entry in reading.index):
        why = ", ".join(f"{taps._one_line(e['slug'], 64)}: {e['refused']}" for e in reading.index[:5])
        raise TapRefused("nothing_installable", f"{reading.origin} offers no skill the hub can install"
                                                + (f" ({why})" if why else ""))
    return reading


async def _well_known(reader: _Reader, address: object) -> Reading:
    url = _checked_url(address)
    if url.endswith(_INDEXES):
        origins = [url]
    elif "/.well-known" in url:
        raise TapRefused("invalid_address", f"give the site's address or its list: https://host{_INDEXES[1]}")
    else:
        origins = [url.rstrip("/") + index for index in _INDEXES]
    for origin in origins:
        try:
            data = await reader.json(origin)
            break
        except SourceMissing:
            continue
    else:
        raise TapRefused("no_index", f"{urlsplit(url).hostname} serves no skill list at {' or '.join(origins)}")
    rows = data.get("skills") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise TapRefused("bad_index", f"{origin} is not a list of skills")
    index, seen = [], set()
    for row in rows[:taps.MAX_TAP_SKILLS]:
        name = str(row.get("name") or "") if isinstance(row, dict) else ""
        if not taps._SLUG.fullmatch(name) or name in seen:
            index.append({"slug": taps._one_line(name, 64) or "unnamed",
                          "refused": "listed_twice" if name in seen else "unsafe_name"})
            continue
        seen.add(name)
        index.append(await _listed(reader, origin, name, row))
    return Reading(WELL_KNOWN, origin, index, truncated=len(rows) > taps.MAX_TAP_SKILLS)


async def _listed(reader: _Reader, origin: str, name: str, row: Mapping) -> dict:
    from .hermes_catalog import is_executable_file

    def refused(reason: str) -> dict:
        return {"slug": name, "refused": reason}

    if "files" not in row:                      # discovery 0.2: one address and its digest
        if row.get("type") != "skill-md":
            return refused("archive_not_supported" if row.get("type") == "archive" else "no_skill_md")
        digest = _DIGEST.fullmatch(str(row.get("digest") or ""))
        if digest is None:
            return refused("no_digest")
        try:
            url = _checked_url(urljoin(origin, str(row.get("url") or "")))
        except (TapRefused, ValueError):
            return refused("unsafe_path")
        if urlsplit(url).netloc != urlsplit(origin).netloc:
            return refused("other_host")
        return await reader.entry(name, url, (), declared={"SKILL.md": digest[1]})
    files = row["files"]
    if not isinstance(files, list) or "SKILL.md" not in files:
        return refused("no_skill_md")
    base = f"{origin.rpartition('/')[0]}/{name}/"
    if len(files) > 200 or not all(taps.valid_path(path, max_parts=8) for path in files):
        return refused("unsafe_path")
    return await reader.entry(name, f"{base}SKILL.md", {(p, base + p) for p in files if p.startswith("references/")},
                              code=any(is_executable_file(p) for p in files))


async def _single(reader: _Reader, address: object) -> Reading:
    url = _checked_url(address)
    if not url.lower().endswith(".md"):
        raise TapRefused("invalid_address", "give the address of the SKILL.md itself")
    raw = await reader.raw(url)
    refs, folder = set(), url.rpartition("/")[0]
    for path in list(dict.fromkeys(_REFERENCE.findall(raw.decode("utf-8", "replace"))))[:MAX_LOOKUPS]:
        if not taps.valid_path(path, max_parts=8):
            continue
        try:                                    # a path in an example is no file of the site
            await reader.raw(f"{folder}/{path}")
        except SourceMissing:
            continue
        refs.add((path, f"{folder}/{path}"))
        if len(refs) > taps.MAX_REFERENCES:
            break
    return Reading(URL, url, [await reader.entry(_name_in(raw), url, refs)])


def _name_in(raw: bytes) -> str:
    """The name a SKILL.md gives itself; "" when it cannot be read."""
    from .hermes_catalog import _frontmatter

    try:
        name = _frontmatter(raw.decode("utf-8")).get("name")
    except (UnicodeDecodeError, ValueError):
        return ""
    return name if isinstance(name, str) else ""


async def _skills_sh(reader: _Reader, address: object) -> Reading:
    from .hermes_catalog import is_executable_file

    owner, repo_name, skill = _registry_parts(SKILLS_SH, address)
    repo, named = f"{owner}/{repo_name}", f"{owner}/{repo_name}/{skill}"
    # By its full name: more repositories than one answer holds share the name of some skills.
    listed = await reader.json(f"https://skills.sh/api/search?q={quote(named, safe='')}&limit=100")
    if not any(row["add"]["address"] == named for row in _skills_sh_rows(listed) if row["kind"] == SKILLS_SH):
        raise TapRefused("not_listed", f"skills.sh does not list {named}")
    newest = await reader.json(f"https://api.github.com/repos/{repo}/commits?per_page=1")
    commit = newest[0].get("sha") if isinstance(newest, list) and newest and isinstance(newest[0], dict) else None
    if not isinstance(commit, str) or not taps._SHA40.fullmatch(commit):
        raise TapRefused("bad_index", f"GitHub named no commit of {repo}")
    row = {"repo": repo, "commit": commit}
    tree = await reader.json(taps._tree_url(row))
    if not isinstance(tree, dict) or not isinstance(tree.get("tree"), list):
        raise TapRefused("bad_index", f"GitHub did not list the files of {repo}")
    paths = [item["path"] for item in tree["tree"][:50_000] if isinstance(item, dict) and item.get("type") == "blob"
             and taps.valid_path(item.get("path"), max_parts=10)]

    def distance(path: str) -> tuple:
        folder = PurePosixPath(path).parent.name            # often the skill's name without the owner's prefix
        return folder != skill, not (folder and skill.endswith(folder)), path.count("/"), path

    for path in sorted((p for p in paths if p.rsplit("/", 1)[-1] == "SKILL.md"), key=distance)[:MAX_LOOKUPS]:
        raw = await reader.raw(taps._raw_url(row, path))
        if _name_in(raw) != skill:
            continue
        base = path.removesuffix("SKILL.md")
        inside = [p.removeprefix(base) for p in paths if p.startswith(base)]
        entry = await reader.entry(
            skill, taps._raw_url(row, path),
            {(p, taps._raw_url(row, base + p)) for p in inside if p.startswith("references/")},
            code=any(is_executable_file(p) for p in inside if base or p.startswith("scripts/")))
        return Reading(SKILLS_SH, f"https://skills.sh/{named}", [entry], version=f"{repo}@{commit}")
    raise TapRefused("not_found_in_repository", f"skills.sh lists {named}, but no SKILL.md the hub looked at in {repo} "
                                                f"@{commit[:8]} has that name"
                     + (" (GitHub cut the list of files)" if tree.get("truncated") else ""))


async def _clawhub(reader: _Reader, address: object) -> Reading:
    from .hermes_catalog import is_executable_file

    owner, slug = _registry_parts(CLAWHUB, address)
    base, who = f"https://clawhub.ai/api/v1/skills/{quote(slug)}", f"ownerHandle={quote(owner)}"
    about = await reader.json(f"{base}?{who}")
    latest = about.get("latestVersion") if isinstance(about, dict) else None
    holder = about.get("owner") if isinstance(about, dict) else None
    version = latest.get("version") if isinstance(latest, dict) else None
    # The registry picks a skill of that name when it does not know the owner: never take another's.
    if not isinstance(holder, dict) or str(holder.get("handle") or "").casefold() != owner.casefold():
        raise TapRefused("not_listed", f"ClawHub does not list {owner}/{slug}")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise TapRefused("bad_index", f"ClawHub names no published version of {owner}/{slug}")
    detail = await reader.json(f"{base}/versions/{quote(version)}?{who}")
    published = detail.get("version") if isinstance(detail, dict) else None
    files = published.get("files") if isinstance(published, dict) else None
    if not isinstance(files, list) or len(files) > 500 or not all(
            isinstance(f, dict) and isinstance(f.get("path"), str) and _SHA64.fullmatch(str(f.get("sha256"))) for f in files):
        raise TapRefused("bad_index", f"ClawHub did not list the files of {owner}/{slug} {version}")
    digests = {f["path"]: f["sha256"] for f in files}
    origin = f"https://clawhub.ai/{owner}/skills/{slug}"
    if "SKILL.md" not in digests:
        return Reading(CLAWHUB, origin, [{"slug": slug[:64], "refused": "no_skill_md"}], version=version)

    def at(path: str) -> str:
        return f"{base}/file?path={quote(path, safe='')}&version={quote(version)}&{who}"

    raw = await reader.raw(at("SKILL.md"))
    entry = await reader.entry(_name_in(raw), at("SKILL.md"), {(p, at(p)) for p in digests if p.startswith("references/")},
                               declared=digests, code=any(is_executable_file(p) for p in digests))
    return Reading(CLAWHUB, origin, [entry], version=version)


# ── searching a registry ────────────────────────────────────────────────────────

def _skills_sh_rows(data: Any) -> list[dict]:
    rows = data.get("skills") if isinstance(data, dict) else None
    out = []
    for row in rows[:200] if isinstance(rows, list) else []:
        source, skill = (row.get("source"), row.get("skillId")) if isinstance(row, dict) else (None, None)
        if not isinstance(skill, str) or not _NAME.fullmatch(skill):
            continue
        if taps.valid_repo(source):
            kind, address = SKILLS_SH, f"{source}/{skill}"
        elif isinstance(source, str) and _HOST.fullmatch(source):   # listed from a website's own list
            kind, address = WELL_KNOWN, f"https://{source}"
        else:
            continue
        out.append({"registry": SKILLS_SH, "kind": kind, "name": skill, "from": source, "description": "",
                    "installs": row.get("installs") if type(row.get("installs")) is int else None,
                    "add": {"kind": kind, "address": address}})
    return out


def _clawhub_rows(data: Any) -> list[dict]:
    rows = data.get("results") if isinstance(data, dict) else None
    out = []
    for row in rows[:200] if isinstance(rows, list) else []:
        owner, slug = (row.get("ownerHandle"), row.get("slug")) if isinstance(row, dict) else (None, None)
        if not all(isinstance(part, str) and _NAME.fullmatch(part) for part in (owner, slug)):
            continue
        out.append({"registry": CLAWHUB, "kind": CLAWHUB, "name": slug, "from": owner,
                    "description": taps._one_line(row.get("summary")),
                    "installs": row.get("downloads") if type(row.get("downloads")) is int else None,
                    "add": {"kind": CLAWHUB, "address": f"{owner}/{slug}"}})
    return out


async def registry_search(registry: str, query: str, fetch: Fetch, *, limit: int = 20) -> list[dict]:
    """What a registry finds for ``query``. Nothing of it is trusted or installable: ``add``
    is what to ask for as a source."""
    said, reader = quote(query.strip(), safe=""), _Reader(fetch)
    if registry == SKILLS_SH:
        rows = _skills_sh_rows(await reader.json(f"https://skills.sh/api/search?q={said}&limit={MAX_FOUND}"))
    elif registry == CLAWHUB:
        rows = _clawhub_rows(await reader.json(f"https://clawhub.ai/api/v1/search?q={said}&limit={MAX_FOUND}"))
    else:
        raise TapRefused("unknown_source_kind")
    return rows[:max(1, min(limit, MAX_FOUND))]


__all__ = ["CLAWHUB", "KINDS", "REGISTRIES", "SKILLS_SH", "URL", "WELL_KNOWN", "Reading", "SitePin", "address_of", "hosts_of",
           "ident", "origin_ok", "pin_of", "read", "registry_search", "request_hosts", "row_ok", "search_hosts",
           "snapshot_of"]
