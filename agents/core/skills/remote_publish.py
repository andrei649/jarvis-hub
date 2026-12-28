"""H352 — publish one approved skill package to a GitHub repository, by pull request.

``request`` takes a package of the local catalog that the owner approved, at the exact
revision they looked at, and queues an irreversible-tier card (``skills.publish``) that
names the repository, the folder, the licence, every file with its digest and the text of the pull
request. Accepting the card opens **one** pull request on a new branch; the base branch is
never written and nothing is forced. What the people of that repository then decide is read
back with ``refresh`` and recorded: merged or closed. It never changes the review of the
package in the local catalog.

``roll_back`` undoes a publication, behind a card of its own. While the pull request is
open it closes it. Once merged it opens a second pull request that returns the folder to
the exact tree it had before (an earlier package, what somebody else had there, or no
folder), and only while the folder still is what this publication left.

**What is sent.** The files of the package as they are stored in the catalog, and not:

* ``SKILL.sig``, which may be made with this hub's own key and proves nothing elsewhere;
* ``manifest.json`` when it is the hub's import record: it can hold a path of this machine.

A package is refused when it states no licence, when the package check calls it dangerous
or sees a key in it, or when a file holds a value of the hub's secret store in plain text.

**When an answer is lost.** The branch is named after the publication, and the commit is
recorded before the branch is made. A second attempt therefore finds the branch and the
pull request of the first, and does not open another.

Every request goes to ``api.github.com`` alone, through the pinned egress client, with a
kernel decision each (``plugin.egress``) and no redirect followed. The key is read when a
request is made and goes into its header only.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlparse

from . import publish_targets as store
from .publish_targets import PublishRefused
from .taps import _one_line, valid_repo

logger = logging.getLogger("jarvis.skills.remote_publish")

APPROVAL_KIND = "skills.publish"
API = "https://api.github.com"
PLUGIN = "skill-publish"
#: One request each, and GitHub allows about 80 requests that create something in a minute.
MAX_FILES = 60
MAX_BYTES = 5 * 1024 * 1024
MAX_REPLY_BYTES = 8 * 1024 * 1024
#: Files of the earlier folder named on a rollback card; the count is always there.
MAX_LISTED = 200
_SHA40 = re.compile(r"[0-9a-f]{40}\Z")
_LICENCE_FILE = re.compile(r"(?:LICEN[CS]E|COPYING)(?:\.[A-Za-z0-9]{1,8})?\Z", re.IGNORECASE)
#: Package-check rules that mean a key would become public.
_KEY_RULES = frozenset({"cred-private-key-block", "cred-embedded-key"})
_BUSY_HERE: set[str] = set()


# ── the package ─────────────────────────────────────────────────────────────────

def blob_id(data: bytes) -> str:
    """The id git gives these bytes."""
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 - git names its objects so
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def tree_id(files: Mapping[str, str]) -> str:
    """The id git gives a folder holding ``{path: blob id}``, every file an ordinary one."""
    here: dict[str, str] = {}
    below: dict[str, dict[str, str]] = {}
    for path, blob in files.items():
        first, _, rest = path.partition("/")
        if rest:
            below.setdefault(first, {})[rest] = blob
        else:
            here[first] = blob
    entries = [(name.encode(), b"100644", blob) for name, blob in here.items()]
    entries += [(name.encode() + b"/", b"40000", tree_id(inner)) for name, inner in below.items()]
    body = b"".join(mode + b" " + name.rstrip(b"/") + b"\0" + bytes.fromhex(oid) for name, mode, oid in sorted(entries))
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 - git names its objects so
    return hashlib.sha1(b"tree %d\0" % len(body) + body, usedforsecurity=False).hexdigest()


def folder_name(name: str) -> str:
    """The folder a skill gets in a target: its name, in the letters a skill source reads."""
    return re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-._")[:64].rstrip("-._")


def _import_record(data: bytes) -> dict | None:
    try:
        found = json.loads(data.decode("utf-8"))
    except ValueError:
        return None
    return found if isinstance(found, dict) and found.get("imported") is True else None


def _cut(text: object, limit: int) -> str:
    """One line of *text*; a longer one ends in an ellipsis, so a card never cuts in silence."""
    line = _one_line(text, limit + 1)
    return line if len(line) <= limit else line[:limit - 1] + "…"


def _origin(record: dict | None) -> str:
    if record is None:
        return ""
    repo, commit = record.get("source_repository"), record.get("source_commit")
    if valid_repo(repo) and isinstance(commit, str) and _SHA40.fullmatch(commit):
        return f"{repo}@{commit}"
    if isinstance(record.get("source_origin"), str) and isinstance(record.get("source_snapshot"), str):
        return _cut(f"{record['source_origin']} (sha256 {record['source_snapshot']})", 400)
    return "another source, with no commit recorded"


def read_package(zip_data: bytes, name: str) -> dict:
    """``{files, left_out, licence, origin, asks}`` of a stored package."""
    from . import install_preview
    from .loader import SkillLoader

    with tempfile.TemporaryDirectory(prefix="nerva-share-") as tmp:
        root = Path(tmp) / "package"
        parts, manifest_bytes, declared = install_preview.unpack(zip_data, root)
        if declared != name or parts != ("SKILL.md",):
            raise PublishRefused("odd_package", "the package does not hold this skill at its top")
        found = [path for path in sorted(root.rglob("*")) if path.is_file()]
        if len(found) > MAX_FILES or sum(path.stat().st_size for path in found) > MAX_BYTES:
            raise PublishRefused("too_large", f"at most {MAX_FILES} files and {MAX_BYTES // (1024 * 1024)} MB "
                                              "can be published")
        files = {path.relative_to(root).as_posix(): path.read_bytes() for path in found}
        manifest = SkillLoader.__new__(SkillLoader)._parse_manifest(root / "SKILL.md", source_bytes=manifest_bytes)
        asks = install_preview.shown_privileges(root)
    if any(part.casefold() == ".git" for path in files for part in path.split("/")):
        raise PublishRefused("odd_package", "the package holds a .git file or folder")
    left_out = [n for n in ("SKILL.sig",) if n in files]
    record = _import_record(files["manifest.json"]) if "manifest.json" in files else None
    if record is not None:
        left_out.append("manifest.json")
    for each in left_out:
        del files[each]
    licence = _cut(manifest.get("license"), 40)
    if not licence:
        licence = next((_cut(f"see {path}", 40) for path in files if _LICENCE_FILE.fullmatch(path)), "")
    return {"files": files, "left_out": left_out, "licence": licence, "origin": _origin(record), "asks": asks}


def _refuse_keys(orch: Any, files: dict[str, bytes], scan: dict) -> None:
    broker = getattr(orch, "secret_broker", None)
    for path, data in files.items():
        if broker is not None and broker.holds(f"{path}\n{data.decode('utf-8', 'replace')}"):
            raise PublishRefused("holds_key", f"{_one_line(path)} holds a value from your secret store; "
                                                 "take it out, publish the skill to the catalog again and approve it")
    for found in scan.get("findings") or ():
        if found.get("rule") in _KEY_RULES:
            raise PublishRefused("holds_key", f"{_one_line(found.get('path'))} line {found.get('line')} looks like "
                                                 "a key; take it out, publish the skill to the catalog again and "
                                                 "approve it")


def _reviewed(orch: Any, name: str, revision: str) -> dict:
    """The catalog's current package of *name*, which must be *revision* and approved."""
    from .marketplace import REVIEW_APPROVED

    current = store.market(orch).versions_view(name)["current"]
    if current["revision"] != revision:
        raise PublishRefused("revision_changed", "the catalog package or its review changed; look at it again")
    if current["review_status"] != REVIEW_APPROVED:
        raise PublishRefused("not_approved", "approve this catalog revision before publishing it")
    return current


def _need_key(orch: Any, key_name: str) -> None:
    broker = getattr(orch, "secret_broker", None)
    sources = getattr(broker, "sources", None)
    if broker is None or not (broker.has(key_name) or (sources is not None and sources.claims(key_name))):
        raise PublishRefused("key_missing", f"store a GitHub key under the name {key_name} first (Secrets panel); it "
                                            "needs to write contents and pull requests of that one repository")


# ── asking ──────────────────────────────────────────────────────────────────────

def _code(text: str) -> str:
    """*text* where a pull request shows it as it is: no mention, link or markup."""
    return "`" + text.replace("`", "'") + "`"


def _payload(row: dict) -> dict:
    """What the card binds. ``target``, ``url`` and ``body`` are the fields every surface shows."""
    kept = ("action", "target_id", "repo", "base", "key_name", "name", "version", "revision", "package_sha256",
            "licence", "files", "left_out", "drops", "branch", "pull_title", "folder_tree", "returns_to", "pull")
    return {"operation": APPROVAL_KIND, "publication": row["id"],
            "target": f"{row['repo']} ({row['base']}), folder {row['folder']}",
            "url": pull_url(row) or f"https://github.com/{row['repo']}", "body": row["pull_body"],
            **{key: row[key] for key in kept if row.get(key) not in (None, "")}}


def pull_url(row: dict) -> str:
    return f"https://github.com/{row['repo']}/pull/{row['pull']}" if row.get("pull") else ""


def _ask(orch: Any, title: str, payload: dict, preview: dict) -> int:
    from agents.core.autonomy import irreversible

    queued = irreversible.enqueue(orch, APPROVAL_KIND, title=title, payload=payload, preview=preview)
    if "pending" not in queued:
        raise PublishRefused(str(queued.get("refused") or "approval_queue_unavailable"),
                             str(queued.get("detail") or ""))
    return queued["pending"]


def _new(target: dict, folder: str, **values: Any) -> dict:
    ident = uuid.uuid4().hex[:12]
    return {"id": ident, "target": target["id"], "target_id": target["id"], "repo": target["repo"],
            "base": target["base"], "folder": folder, "key_name": target["key_name"], "state": "requested",
            "branch": f"{store.BRANCH_PREFIX}{folder.rsplit('/', 1)[-1]}-{ident}", "requested_at": time.time(), **values}


def request(orch: Any, *, name: str, target: str, expected_revision: str) -> dict:
    """Queue the card that publishes one approved package. Reads and checks; sends nothing."""
    where = store.active(orch, target)
    current = _reviewed(orch, name, expected_revision)
    zip_data = store.market(orch).preview_package(name, expected_revision)
    package = read_package(zip_data, name)
    if not package["licence"]:
        raise PublishRefused("no_licence", "this skill states no licence, so nobody could reuse it: add a license "
                                           "line to its SKILL.md or a LICENSE file, publish it to the catalog again "
                                           "and approve it")
    scan = store.market(orch).review_package(zip_data)
    if scan.get("verdict") not in ("safe", "caution"):
        raise PublishRefused("scan_dangerous", "the package check calls this package dangerous", scan=scan)
    _refuse_keys(orch, package["files"], scan)
    _need_key(orch, where["key_name"])
    slug = folder_name(name)
    if not slug:
        raise PublishRefused("invalid_name", "the skill's name has no letter or digit a folder could be named after")
    folder = f"{where['path']}/{slug}"
    blobs = {path: blob_id(data) for path, data in package["files"].items()}
    files = [{"path": path, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
             for path, data in package["files"].items()]
    earlier = store.publications(orch, target=where["id"], folder=folder)
    taken = next((row["name"] for row in earlier if row["state"] in (*store.BUSY, "merged") and row["name"] != name), None)
    if taken is not None:
        raise PublishRefused("folder_taken", f"the folder {folder} already belongs to your skill {_cut(taken, 64)}")
    version = _cut(current["version"], 24)
    shown = _cut(name, 64)
    values = {"action": "publish", "name": name, "version": version, "revision": expected_revision,
              "package_sha256": current["sha256"], "licence": package["licence"], "files": files,
              "left_out": package["left_out"], "folder_tree": tree_id(blobs)}
    body = (f"Skill {_code(shown)} {_code(version)}\nLicence: {_code(package['licence'])}\n"
            f"Package SHA-256: {current['sha256']}")
    if package["origin"]:
        body += f"\nFrom: {_code(_cut(package['origin'], 150))}"
    values |= {"pull_title": f"Publish skill {shown} {version}", "pull_body": body}
    # The same package again after a failure goes on with the branch it had, so what an
    # earlier attempt left there is found instead of doubled.
    again = next((row for row in earlier if row["state"] == "failed" and row["action"] == "publish"), None)
    if again is not None and all(again.get(key) == value for key, value in
                                 {**values, "repo": where["repo"], "base": where["base"],
                                  "key_name": where["key_name"]}.items()):
        row = {**again, "state": "requested", "reason": "", "requested_at": time.time()}
    else:
        row = _new(where, folder, **values)
    preview = {"action": "Open a pull request with one skill", "repository": row["repo"], "base_branch": row["base"],
               "folder": folder, "skill": shown, "version": version, "licence": package["licence"],
               "from": package["origin"] or "this hub", "files": [f"{f['path']} ({f['bytes']} bytes)" for f in files],
               "left_out": package["left_out"], "asks_for": package["asks"], "check": _check_words(scan),
               "pull_request": f"{values['pull_title']}\n\n{body}",
               "effect": ("everyone who can read that repository can read these files, also if the pull request is "
                          "closed later; the folder will hold exactly these files once it is merged")}
    row = store.insert(orch, row, zip_data, lambda: _ask(
        orch, f"Publish skill {shown} {version} to {row['repo']} (pull request into {row['base']}, {len(files)} "
              f"file{'' if len(files) == 1 else 's'}, licence {package['licence']})", _payload(row), preview))
    _note(orch, row, "request", f"asked to publish {shown} {version} to {row['repo']}")
    return {"pending": row["task_id"], "publication": public(row), "card": preview}


def _check_words(scan: dict) -> str:
    from .package_scan import noted

    return noted(scan) or "nothing serious found"


def roll_back(orch: Any, ident: str) -> dict:
    """Queue the card that takes one publication back: closing the open pull request, or one
    that returns the folder of a merged one to what it was."""
    row = store.get(orch, ident)
    where = store.active(orch, row["target"])
    _need_key(orch, where["key_name"])
    shown = _cut(row["name"], 64)
    if row["state"] == "open":
        if row.get("withdraw_task") and not store.card_over(orch, row["withdraw_task"]):
            raise PublishRefused("already_requested", "closing this pull request already waits for your decision")
        task_id = _ask(orch, f"Close pull request {row['pull']} of {row['repo']} (skill {shown} {row['version']})",
                           {**_payload(row), "action": "withdraw", "key_name": where["key_name"], "body": "Close this pull request without merging it."},
                           {"action": "Close an open pull request", "pull_request": pull_url(row), "skill": shown,
                            "version": row["version"],
                            "effect": "it is not merged; its branch stays, and who can read the repository still can "
                                      "read the files"})
        store.change(orch, ident, expect=("open",), withdraw_task=task_id)
        return {"pending": task_id, "action": "withdraw", "publication": public(store.get(orch, ident))}
    if row["state"] != "merged":
        raise PublishRefused("nothing_to_roll_back", "only an open or a merged pull request can be taken back")
    if any(where[key] != row[key] for key in ("repo", "base")):
        raise PublishRefused("target_changed", "the publish target now names another branch than this publication used")
    earlier = store.publications(orch, target=row["target"], folder=row["folder"])
    newest = next(other for other in earlier if other["state"] == "merged" and other["base"] == row["base"])
    # A later change that was itself taken back left the folder as this one had made it.
    if newest["id"] != ident and newest["folder_tree"] != row["folder_tree"]:
        raise PublishRefused("not_latest", "a later change of this skill was merged; take that one back first",
                             publication=newest["id"])
    before = row.get("before_tree") or ""
    known = next((other for other in earlier if other["id"] != ident and other.get("folder_tree") == before
                  and other["action"] == "publish"), None)
    returns_to = ("no folder: the skill was not there before" if not before
                  else f"version {known['version']}, package SHA-256 {known['package_sha256']}" if known
                  else f"the files that were there before, folder id {before}")
    files = row.get("before_files") or []
    body = f"Returns {_code(row['folder'])} to {returns_to}.\nTakes back #{row['pull']}."
    new = _new(where, row["folder"], action="rollback", name=row["name"], version=known["version"] if known else "",
               package_sha256=known["package_sha256"] if known else "", licence=known["licence"] if known else "",
               folder_tree=before, expects_tree=row["folder_tree"], takes_back=ident, returns_to=returns_to,
               files=files, drops=[] if before else [f["path"] for f in row["files"]],
               pull_title=f"Take back skill {shown} {row['version']}".rstrip(), pull_body=body)
    preview = {"action": "Open a pull request that takes a published skill back", "repository": new["repo"],
               "base_branch": new["base"], "folder": new["folder"], "skill": shown, "returns_to": returns_to,
               "files": [f["path"] for f in files], "files_total": row.get("before_count", 0),
               "removes": new["drops"],
               "pull_request": f"{new['pull_title']}\n\n{body}",
               "effect": "the folder returns to that state once the pull request is merged; the published commits stay "
                         "in the history of the repository"}
    new = store.insert(orch, new, None, lambda: _ask(
        orch, f"Take skill {shown} back in {new['repo']} (pull request into {new['base']}, returns to "
              f"{'version ' + known['version'] if known else 'the earlier files' if before else 'no folder'})",
        _payload(new), preview))
    _note(orch, new, "rollback_request", f"asked to take {shown} back in {new['repo']}")
    return {"pending": new["task_id"], "action": "rollback", "publication": public(new), "card": preview}


# ── GitHub ──────────────────────────────────────────────────────────────────────

def _gate(orch: Any, what: str = "skill publishing"):
    """The kernel's ``plugin.egress`` decision for every request; only a grant sends."""
    from agents.core.action_origin import current_action_origin
    from agents.core.kernel import Action, Verdict
    from agents.core.kernel.binding import make_action_kernel

    def decide(plugin: str, method: str, url: str, host: str) -> str | None:
        if host != urlparse(API).hostname:
            return "host_not_allowed"
        try:
            kernel = make_action_kernel(orch)
            if kernel is None:
                return "governance_unavailable"
            decision = kernel(Action(kind="plugin.egress", agent=plugin, title=f"{what} {method} {host}",
                                     payload={"plugin": plugin, "method": method, "host": host, "url": url,
                                              "risk_tier": 2}, origin=current_action_origin()))
            return None if decision.verdict is Verdict.GRANT else decision.reason or "not_granted"
        except Exception:  # noqa: BLE001 — fail closed
            logger.warning("%s egress gate failed closed", what, exc_info=True)
            return "governance_unavailable"

    return decide


class _LostAnswer(PublishRefused):
    """The request may have arrived; its answer did not."""


class _GitHub:
    """The few calls of one repository. A refusal names what to do, never GitHub's own text."""

    def __init__(self, client: Any, repo: str, key: str):
        self._client, self.repo = client, repo
        self._headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                         "Authorization": f"Bearer {key}"}

    async def call(self, method: str, path: str, body: dict | None = None, *, missing: bool = False) -> Any:
        """The parsed answer; None for a 404 when *missing* allows one."""
        from agents.core.http_client import PluginEgressError

        reply = bytearray()
        try:
            async with self._client.stream(method, f"{API}/repos/{self.repo}{path}", follow_redirects=False,
                                           headers=self._headers, **({"json": body} if body is not None else {})) as got:
                status = got.status_code
                if status < 300:
                    async for chunk in got.aiter_bytes():
                        reply.extend(chunk)
                        if len(reply) > MAX_REPLY_BYTES:
                            raise PublishRefused("reply_too_large", "GitHub's answer is too large to read whole")
        except PublishRefused:
            raise
        except PluginEgressError as exc:
            raise PublishRefused("egress_denied", "the hub did not allow a request to GitHub; check the kill switch "
                                                  "and the blocked websites") from exc
        except Exception as exc:  # noqa: BLE001 — by type alone: its text can hold the address
            logger.warning("a skill publishing request got no answer (type=%s)", type(exc).__name__)
            raise _LostAnswer("no_answer", "GitHub did not answer") from exc
        if status == 404 and missing:
            return None
        if status >= 500:
            raise _LostAnswer("no_answer", f"GitHub answered {status}")
        if status >= 300:
            raise self._refusal(status)
        try:
            return json.loads(bytes(reply))
        except ValueError as exc:
            raise _LostAnswer("bad_answer", "GitHub's answer could not be read") from exc

    def _refusal(self, status: int) -> PublishRefused:
        if status in (301, 302, 307, 308):
            return PublishRefused("repository_moved", "the repository has another address now; add it as a publish "
                                                      "target under its new name")
        return PublishRefused(*{
            401: ("key_refused", "GitHub refused the stored key; store a new one"),
            403: ("key_refused", "the stored key may not do this, or its request limit is used up; it needs to write "
                                 "contents and pull requests of this repository"),
            404: ("not_found_there", "GitHub does not show this repository or branch to the stored key"),
            409: ("empty_repository", "the repository is empty or being changed; it needs a first commit"),
        }.get(status, ("refused_there", f"GitHub refused the request ({status})")))

    async def tip(self, branch: str) -> str | None:
        got = await self.call("GET", f"/git/ref/heads/{quote(branch, safe='/')}", missing=True)
        return None if got is None else _sha(got.get("object") if isinstance(got, dict) else None)

    async def tree_of(self, commit: str) -> str:
        got = await self.call("GET", f"/git/commits/{commit}")
        return _sha(got.get("tree") if isinstance(got, dict) else None)

    async def folder(self, tree: str, path: str) -> str:
        """The tree id of the folder *path*, "" when there is none."""
        for part in path.split("/"):
            got = await self.call("GET", f"/git/trees/{tree}")
            entry = next((e for e in _entries(got) if e.get("path") == part), None)
            if entry is None:
                if got.get("truncated"):
                    raise PublishRefused("target_too_large", "GitHub does not list every file of this repository")
                return ""
            if entry.get("type") != "tree":
                raise PublishRefused("folder_is_a_file", f"{path} is not a folder in that repository")
            tree = _sha(entry)
        return tree

    async def listing(self, tree: str) -> tuple[list[dict], int]:
        got = await self.call("GET", f"/git/trees/{tree}?recursive=1")
        files = [{"path": _one_line(e.get("path"), 300), "blob": _sha(e)} for e in _entries(got) if e.get("type") != "tree"]
        return files[:MAX_LISTED], len(files)

    async def pull_of(self, branch: str) -> dict | None:
        query = urlencode({"state": "all", "head": f"{self.repo.split('/')[0]}:{branch}"})
        got = await self.call("GET", f"/pulls?{query}")
        if not isinstance(got, list):
            raise _LostAnswer("bad_answer", "GitHub's answer could not be read")
        for pull in got:                  # the filter is GitHub's; what comes back is checked here
            head = pull.get("head") if isinstance(pull, dict) else None
            repo = head.get("repo") if isinstance(head, dict) else None
            if (isinstance(repo, dict) and head.get("ref") == branch
                    and str(repo.get("full_name")).casefold() == self.repo.casefold()):
                return pull
        return None


def _entries(got: Any) -> list[dict]:
    if not isinstance(got, dict) or not isinstance(got.get("tree"), list):
        raise _LostAnswer("bad_answer", "GitHub's answer could not be read")
    return [entry for entry in got["tree"] if isinstance(entry, dict)]


def _sha(got: Any) -> str:
    sha = got.get("sha") if isinstance(got, dict) else None
    if not isinstance(sha, str) or not _SHA40.fullmatch(sha):
        raise _LostAnswer("bad_answer", "GitHub's answer could not be read")
    return sha


def _number(pull: Any) -> int:
    number = pull.get("number") if isinstance(pull, dict) else None
    if type(number) is not int or number < 1:
        raise _LostAnswer("bad_answer", "GitHub's answer could not be read")
    return number


def _read_key(orch: Any, key_name: str) -> str:
    from agents.core.security.secret_broker import SecretBroker

    broker = getattr(orch, "secret_broker", None)
    out = broker.inject(SecretBroker.reference(key_name), approved=True, background=True) if broker is not None else {}
    value = "" if out.get("blocked") else str(out.get("text") or "").strip()
    if not value or not value.isascii() or not value.isprintable():
        raise PublishRefused("key_missing", f"no usable GitHub key is stored under the name {key_name}")
    return value


@asynccontextmanager
async def _github(orch: Any, row: dict) -> AsyncIterator[_GitHub]:
    from agents.core.http_client import RequiredEgressHTTPClient

    key = await asyncio.to_thread(_read_key, orch, row["key_name"])
    importer = getattr(orch, "skill_importer", None)
    client = RequiredEgressHTTPClient(plugin_name=PLUGIN, authorize_egress=_gate(orch),
                                      resolver=getattr(importer, "_remote_resolver", None),
                                      transport_factory=getattr(importer, "_remote_transport_factory", None))
    async with client:
        yield _GitHub(client, row["repo"], key)


# ── the accepted card ───────────────────────────────────────────────────────────

async def apply_approved(task: Any, orch: Any) -> dict:
    """A person accepted the card: do what it says, only as it was asked."""
    refusal, payload = store.card_problem(task)
    if refusal:
        return refusal
    task_id = getattr(task, "id", None)
    ident = str(payload.get("publication") or "")
    try:
        row = await asyncio.to_thread(store.get, orch, ident)
    except PublishRefused:
        return {"status": "refused", "reason": "not_requested"}
    if payload.get("action") == "withdraw":
        return await _withdraw(orch, row, task_id, payload)
    if row.get("task_id") != task_id:
        return {"status": "refused", "reason": "not_requested"}
    if row["state"] not in ("requested", "sending") or ident in _BUSY_HERE:
        return {"status": "refused", "reason": "already_applied"}
    if any(payload.get(key) != value for key, value in _payload(row).items()):
        return {"status": "refused", "reason": "payload_changed"}
    _BUSY_HERE.add(ident)
    try:
        files = await asyncio.to_thread(_ready, orch, row)
        row = await asyncio.to_thread(store.change, orch, ident, state="sending",
                                      approved_by=str(getattr(task, "decided_by", "") or "owner"))
        async with _github(orch, row) as github:
            pull = await _open(orch, github, row, files)
        return await _settled(orch, row, pull)
    except PublishRefused as exc:
        sent = (await asyncio.to_thread(store.get, orch, ident)).get("commit")
        lost = isinstance(exc, _LostAnswer) and bool(sent)
        await asyncio.to_thread(store.change, orch, ident, state="unconfirmed" if lost else "failed", reason=exc.code,
                                reason_text=exc.detail)
        _note(orch, row, "failed", f"publishing {_cut(row['name'], 64)} to {row['repo']} stopped: {exc.code}")
        return {"status": "failed" if isinstance(exc, _LostAnswer) else "refused", "reason": exc.code,
                "detail": exc.detail, "publication": ident}
    finally:
        _BUSY_HERE.discard(ident)


def _ready(orch: Any, row: dict) -> dict[str, bytes]:
    """The files to send, checked against the card once more; {} for a rollback."""
    where = store.active(orch, row["target"])
    if any(where[key] != row[key] for key in ("repo", "base", "key_name")):
        raise PublishRefused("target_changed", "the publish target was changed after this was asked")
    if row["action"] == "rollback":
        return {}
    _reviewed(orch, row["name"], row["revision"])
    zip_data = store.package(orch, row["id"])
    if zip_data is None or hashlib.sha256(zip_data).hexdigest() != row["package_sha256"]:
        raise PublishRefused("package_changed", "the stored package is not the one on the card")
    files = read_package(zip_data, row["name"])["files"]
    if [(f["path"], f["sha256"]) for f in row["files"]] != [
            (path, hashlib.sha256(data).hexdigest()) for path, data in files.items()]:
        raise PublishRefused("package_changed", "the stored package is not the one on the card")
    _refuse_keys(orch, files, {})       # a key stored since the card was made counts too
    return files


async def _open(orch: Any, github: _GitHub, row: dict, files: dict[str, bytes]) -> dict:
    """The one pull request of this publication, found or made."""
    pull = await github.pull_of(row["branch"])
    if pull is not None:
        return pull
    tip = await github.tip(row["branch"])
    if tip is not None and tip != row.get("commit"):
        raise PublishRefused("branch_changed", "the branch for this pull request holds something else; delete it in "
                                               "the repository, then publish again")
    if tip is None:
        commit = await _commit(orch, github, row, files)
        await github.call("POST", "/git/refs", {"ref": f"refs/heads/{row['branch']}", "sha": commit})
    pull = await github.call("POST", "/pulls", {"title": row["pull_title"], "body": row["pull_body"],
                                                "head": row["branch"], "base": row["base"]})
    _number(pull)
    return pull


async def _commit(orch: Any, github: _GitHub, row: dict, files: dict[str, bytes]) -> str:
    """A commit on top of the base branch in which the folder is what the card says. It is
    recorded before any branch names it, and no branch does yet."""
    base = await github.tip(row["base"])
    if base is None:
        raise PublishRefused("not_found_there", f"GitHub does not show {row['repo']} or its branch {row['base']} to the "
                                                "stored key")
    root = await github.tree_of(base)
    now = await github.folder(root, row["folder"])
    if row["action"] == "rollback" and now != row["expects_tree"]:
        raise PublishRefused("target_changed", "that folder changed after the skill was merged, so nothing was taken "
                                               "back; publish the version you want instead")
    if now == row["folder_tree"]:
        raise PublishRefused("nothing_to_change", "that folder already holds exactly these files")
    seen: dict[str, Any] = {"before_tree": now, "before_files": [], "before_count": 0}
    if now:
        seen["before_files"], seen["before_count"] = await github.listing(now)
    if row["action"] == "publish":
        entries = []
        for path, data in files.items():
            made = await github.call("POST", "/git/blobs", {"content": base64.b64encode(data).decode("ascii"),
                                                            "encoding": "base64"})
            if _sha(made) != blob_id(data):
                raise PublishRefused("mismatch_there", "GitHub stored other bytes than the ones that were sent")
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob_id(data)})
        folder = _sha(await github.call("POST", "/git/trees", {"tree": entries}))
        if folder != row["folder_tree"]:
            raise PublishRefused("mismatch_there", "GitHub built another folder than the one on the card")
    if row["folder_tree"]:
        change = [{"path": row["folder"], "mode": "040000", "type": "tree", "sha": row["folder_tree"]}]
    else:
        change = [{"path": f"{row['folder']}/{path}", "mode": "100644", "type": "blob", "sha": None}
                  for path in row["drops"]]
    tree = _sha(await github.call("POST", "/git/trees", {"base_tree": root, "tree": change}))
    if await github.folder(tree, row["folder"]) != row["folder_tree"]:
        raise PublishRefused("mismatch_there", "GitHub built another folder than the one on the card")
    commit = _sha(await github.call("POST", "/git/commits", {"message": row["pull_title"], "tree": tree,
                                                             "parents": [base]}))
    await asyncio.to_thread(store.change, orch, row["id"], commit=commit, base_commit=base, **seen)
    return commit


async def _settled(orch: Any, row: dict, pull: dict) -> dict:
    """Record what GitHub says of the pull request now."""
    number = _number(pull)
    stored = await asyncio.to_thread(store.get, orch, row["id"])
    merged = pull.get("merged") is True or bool(pull.get("merged_at"))
    state = "merged" if merged else "closed" if pull.get("state") == "closed" else "open"
    values: dict[str, Any] = {"state": state, "pull": number, "reason": "", "reason_text": "",
                              "checked_at": time.time()}
    head = pull.get("head") if isinstance(pull.get("head"), dict) else {}
    if stored.get("commit") and isinstance(head.get("sha"), str):
        values["changed_there"] = head["sha"] != stored["commit"]
    if merged and isinstance(pull.get("merge_commit_sha"), str) and _SHA40.fullmatch(pull["merge_commit_sha"]):
        values["merge_commit"] = pull["merge_commit_sha"]
    if state == "open":
        values["withdrawn"] = False         # a close of ours that was asked for never arrived
    if state != stored["state"] and state != "open":
        values["decided_at"] = time.time()
    changed = await asyncio.to_thread(store.change, orch, row["id"], **values)
    if changed is None:
        raise PublishRefused("not_found")
    if state != stored["state"]:
        words = {"open": "was opened", "merged": "was merged", "closed": "was closed without merging"}[state]
        _note(orch, changed, state, f"pull request {number} of {row['repo']} for {_cut(row['name'], 64)} {words}")
    return {"status": "ok", "publication": row["id"], "state": state, "url": pull_url(changed)}


async def _withdraw(orch: Any, row: dict, task_id: Any, payload: dict) -> dict:
    if row.get("withdraw_task") != task_id:
        return {"status": "refused", "reason": "not_requested"}
    if payload.get("pull") != row.get("pull") or payload.get("repo") != row["repo"]:
        return {"status": "refused", "reason": "payload_changed"}
    try:
        where = await asyncio.to_thread(store.active, orch, row["target"])
        if payload.get("key_name") != where["key_name"]:
            raise PublishRefused("target_changed", "the publish target was changed after this was asked")
        async with _github(orch, {**row, "key_name": where["key_name"]}) as github:
            pull = await github.call("GET", f"/pulls/{row['pull']}")
            if isinstance(pull, dict) and pull.get("state") == "open":
                # Before it is sent: when the answer is lost, a check still knows who closed it.
                await asyncio.to_thread(store.change, orch, row["id"], withdrawn=True)
                pull = await github.call("PATCH", f"/pulls/{row['pull']}", {"state": "closed"})
        done = await _settled(orch, row, pull)
    except PublishRefused as exc:
        if not isinstance(exc, _LostAnswer):
            await asyncio.to_thread(store.change, orch, row["id"], withdrawn=False)
        return {"status": "failed" if isinstance(exc, _LostAnswer) else "refused", "reason": exc.code,
                "detail": exc.detail, "publication": row["id"]}
    if done["state"] == "merged":
        return {**done, "status": "refused", "reason": "already_merged"}
    return done


async def refresh(orch: Any, ident: str) -> dict:
    """Ask GitHub what became of one pull request, and record it. Sends no change."""
    row = await asyncio.to_thread(store.get, orch, ident)
    if row["state"] not in ("open", "closed", "unconfirmed"):
        return public(row)              # merged is final; the others have nothing there to ask about
    where = await asyncio.to_thread(store.active, orch, row["target"])
    async with _github(orch, {**row, "key_name": where["key_name"]}) as github:
        if row.get("pull"):
            pull = await github.call("GET", f"/pulls/{row['pull']}")
        else:
            pull = await github.pull_of(row["branch"])
    if pull is None:
        await asyncio.to_thread(store.change, orch, ident, expect=("unconfirmed",), state="failed",
                                reason="no_pull_request", reason_text="no pull request was opened; publish it again")
    else:
        if row.get("pull") and _number(pull) != row["pull"]:
            raise _LostAnswer("bad_answer", "GitHub's answer could not be read")
        await _settled(orch, row, pull)
    return public(await asyncio.to_thread(store.get, orch, ident))


# ── what the screens get ────────────────────────────────────────────────────────

_DECISION = {"merged": "approved", "closed": "rejected", "open": "pending"}


def public(row: dict) -> dict:
    kept = ("id", "action", "target", "repo", "base", "folder", "state", "task_id", "name", "version", "revision",
            "package_sha256", "licence", "files", "left_out", "branch", "commit", "merge_commit", "pull", "reason",
            "reason_text", "takes_back", "returns_to", "requested_at", "updated_at", "checked_at", "decided_at",
            "approved_by", "changed_there")
    return {**{key: row[key] for key in kept if row.get(key) not in (None, "")}, "url": pull_url(row),
            "decision": "withdrawn" if row["state"] == "closed" and row.get("withdrawn")
            else _DECISION.get(row["state"], "none")}


def _note(orch: Any, row: dict, action: str, why: str) -> None:
    store.record_intent(orch, row.get("approved_by") or "owner", f"skill.publish.{action}", why,
                {"publication": row["id"], "target": row["target"], "revision": row.get("revision", ""),
                 "package_sha256": row.get("package_sha256", ""), "pull": row.get("pull")})


__all__ = ["APPROVAL_KIND", "apply_approved", "blob_id", "folder_name", "public", "pull_url", "read_package",
           "refresh", "request", "roll_back", "tree_id"]
