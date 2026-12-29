"""H028: the installed extensions, one by one: what each asked for against what it got, where it came
from, and how it goes away with everything that belongs to it.

``routers/plugins.py`` keeps the author's path in (install, consent, activate). These routes are the
owner's alone, and the ones that change something take a request from the hub's own page only. A
removal needs no approval card: it only takes away, and nothing of it runs from the first step on.

H148: an extension from a Git address. ``git/preview`` reads it and shows the code, installs nothing
and keeps nothing; ``git/install`` reads the same commit again, refuses anything but the bytes that
were shown, and hands them to the pipeline an author's folder takes, card included. Every request goes
through the kernel's ``plugin.egress`` gate to the one host of the address, which has to be public.

H356: the owner's sources of extensions (``extensions/catalog.py``). Adding one reads which extensions
a repository holds at a commit and queues a card; searching reads only what was approved.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agents.core.app_state import get_orch
from agents.core.web_helpers import nocache_json

from ._deps import admin_guard
from .skill_setup import WRITE_GUARDS

logger = logging.getLogger("jarvis.routers.extension_packages")

router = APIRouter(tags=["plugins"])

NAME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
_STATUS = {"git_egress_denied": 403, "git_unreachable": 502, "git_answer_damaged": 502, "address_moved": 422,
           "approval_queue_unavailable": 503,
           "not_installed": 404, "acquisition_unavailable": 503, "acquisition_disabled": 409,
           "install_requests_unavailable": 503, "source_not_found": 404, "signing_store_unavailable": 503, "sources_unavailable": 503, "remove_incomplete": 503}


def _refused(exc, fallback: int = 409):
    return nocache_json({"ok": False, "reason": exc.reason, "detail": exc.detail},
                        status_code=_STATUS.get(exc.reason, fallback))


@router.get("/api/plugins/extension-packages", dependencies=[Depends(admin_guard)])
async def extension_packages():
    """The installed extensions, with what was left over from ones that are gone."""
    from agents.core.extensions import lifecycle

    orch = get_orch()
    acquisition = getattr(orch, "acquisition", None)
    try:
        await lifecycle.settled(acquisition)       # composed here, on the loop, never by two threads at once
        return nocache_json(await asyncio.to_thread(lifecycle.listing, acquisition, orch))
    except lifecycle.LifecycleRefused as exc:
        return _refused(exc)


@router.get("/api/plugins/extension-packages/{extension_id}", dependencies=[Depends(admin_guard)])
async def extension_package(extension_id: str = Path(pattern=NAME_PATTERN)):
    """One installed extension: declared against granted, its signature, source and versions."""
    from agents.core.extensions import lifecycle

    orch = get_orch()
    acquisition = getattr(orch, "acquisition", None)
    try:
        await lifecycle.settled(acquisition)
        return nocache_json(await asyncio.to_thread(lifecycle.show, acquisition, extension_id, orch))
    except lifecycle.LifecycleRefused as exc:
        return _refused(exc)


@router.delete("/api/plugins/extension-packages/{extension_id}", dependencies=WRITE_GUARDS)
async def extension_package_remove(request: Request, extension_id: str = Path(pattern=NAME_PATTERN),
                                   package_hash: str | None = Query(default=None, pattern=r"^[0-9a-f]{64}$")):
    """Remove an extension: agreement, tools, restart hint, waiting card and every version of its package."""
    from agents.core.extensions import lifecycle
    from agents.core.routers.plugins import withdraw_consent

    orch = get_orch()
    try:
        done = await lifecycle.remove(getattr(orch, "acquisition", None), extension_id, orch=orch,
                                      withdraw=lambda name: withdraw_consent(request.app, name), package_hash=package_hash)
    except lifecycle.LifecycleRefused as exc:
        return _refused(exc)
    return nocache_json({"ok": True, **done})


class RollbackBody(BaseModel):
    """Both by the hash the owner saw: what is installed now, and the kept version that comes back."""

    model_config = ConfigDict(extra="forbid", strict=True)
    package_hash: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    to: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/api/plugins/extension-packages/{extension_id}/rollback", dependencies=WRITE_GUARDS)
async def extension_package_rollback(body: RollbackBody, extension_id: str = Path(pattern=NAME_PATTERN)):
    """Bring a kept earlier version of an extension back (H571). It runs only after an activation."""
    from agents.core.extensions import lifecycle
    from agents.core.routers.plugins import _extension_menu_refresh

    orch = get_orch()
    try:
        done = await lifecycle.rollback(getattr(orch, "acquisition", None), extension_id, orch=orch,
                                        package_hash=body.package_hash, to=body.to)
    except lifecycle.LifecycleRefused as exc:
        return _refused(exc)
    _extension_menu_refresh(orch)
    return nocache_json({"ok": True, **done})


@router.get("/api/plugins/extension-packages/{extension_id}/files", dependencies=[Depends(admin_guard)])
async def extension_package_files(extension_id: str = Path(pattern=NAME_PATTERN)):
    """The three files of an installed extension, as they were signed, so that a pack can carry them (H571)."""
    from agents.core.extensions import lifecycle

    orch = get_orch()
    acquisition = getattr(orch, "acquisition", None)
    try:
        await lifecycle.settled(acquisition)
        return nocache_json(await asyncio.to_thread(lifecycle.files, acquisition, extension_id))
    except lifecycle.LifecycleRefused as exc:
        return _refused(exc)


# ── H148: from a Git address ────────────────────────────────────────────────────

#: Reading one repository may take this long in all.
GIT_SECONDS = 90.0


def _git_transport():
    """``(resolver, transport_factory)`` of the governed client; None for both selects the real ones
    (module-level so that a test can serve a repository without a network)."""
    return None, None


@asynccontextmanager
async def _asking(orch, host: str, what: str):
    """:data:`git_read.Ask` over the hub's governed client: this host only, public addresses only,
    no redirect, no sign-in, nothing kept."""
    from agents.core.extensions.git_read import GitRefused
    from agents.core.http_client import (
        PluginEgressError,
        RequiredEgressHTTPClient,
        name_lookup_failed,
    )
    from agents.core.resilience import CircuitBreaker

    from .skill_taps import _egress_gate

    resolver, factory = _git_transport()
    client = RequiredEgressHTTPClient(
        plugin_name="extension-fetch", authorize_egress=_egress_gate(orch, [0], what, frozenset({host})),
        # A breaker of its own: a host that does not answer says nothing about the next one.
        circuit_breaker=CircuitBreaker(key=f"extension-fetch:{host}"), resolver=resolver, transport_factory=factory)

    async def ask(method: str, url: str, body: bytes | None, limit: int) -> bytes:
        headers = {"Git-Protocol": "version=2", "User-Agent": "git/nerva"}
        if body is not None:
            headers |= {"Content-Type": "application/x-git-upload-pack-request",
                        "Accept": "application/x-git-upload-pack-result"}
        status, answer = 0, bytearray()
        try:
            async with client.stream(method, url, follow_redirects=False, headers=headers,
                                     **({} if body is None else {"content": body})) as response:
                status = response.status_code
                if status == 200:
                    async for chunk in response.aiter_bytes():
                        answer += chunk
                        if len(answer) > limit:
                            break
        except PluginEgressError as exc:
            if name_lookup_failed(exc):
                raise GitRefused("git_unreachable", f"{host} was not found") from exc
            if "authorization refused" in str(exc) or "authorization failed" in str(exc):
                raise GitRefused("git_egress_denied", f"the Action Kernel did not let the hub ask {host}; the kill switch, "
                                                      "plan mode or a rule of yours can be why") from exc
            raise GitRefused("git_egress_denied", f"the hub may not ask {host}: it is on your own network, or your website "
                                                  "rules refuse it. Give Nerva the folder from your disk instead") from exc
        except Exception as exc:  # noqa: BLE001 - never the words of the other side
            logger.warning("reading a Git repository failed (type=%s)", type(exc).__name__)
            raise GitRefused("git_unreachable", f"{host} did not answer, or the connection broke off") from exc
        if 300 <= status < 400:
            raise GitRefused("address_moved", f"{host} sends the hub to another address, which it does not follow; give the "
                                              "address the repository has now")
        if status in (401, 403, 404, 410):
            raise GitRefused("not_a_git_repository", f"{host} has no public Git repository at that address (a private one "
                                                     "answers the same)")
        if status != 200:
            raise GitRefused("git_unreachable", f"{host} answered with an error ({status})")
        if len(answer) > limit:
            raise GitRefused("repository_too_large", "that commit holds more than Nerva reads for an extension; give Nerva "
                                                     "the folder from your disk")
        return bytes(answer)

    async with client:
        yield ask


async def _fetched(orch, address, what: str, **kwargs):
    from agents.core.extensions.git_read import GitRefused
    from agents.core.extensions.git_source import read_extension

    try:
        async with asyncio.timeout(GIT_SECONDS), _asking(orch, address.host, what) as ask:
            return await read_extension(address, ask, **kwargs)
    except TimeoutError:
        raise GitRefused("git_unreachable", f"{address.host} took longer than {int(GIT_SECONDS)} seconds") from None


def _file_view(text: str) -> dict:
    import hashlib

    from agents.core.extensions.git_source import readable

    shown, hidden = readable(text)
    return {"text": shown, "hidden": hidden, "bytes": len(text.encode("utf-8")),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def _review(fetched, acquisition) -> dict:
    """What the owner reads before he asks for the install. The checks are the install's first step,
    so a package that cannot be installed says so here."""
    from agents.core.extensions import lifecycle, submission
    from agents.core.extensions.capabilities import consent_screen
    from agents.core.extensions.packs import _pins

    authored, manifest = fetched.authored, fetched.authored.manifest
    checks = {"ok": True, "reason": "", "detail": ""}
    try:
        submission.check_source(authored)
    except submission.SubmissionError as exc:
        checks = {"ok": False, "reason": exc.reason, "detail": exc.detail}
    record = lifecycle.opened(acquisition).packages.get(manifest.id)
    decision = lifecycle._consent(acquisition).check(manifest).as_dict()
    return {"url": fetched.address.url, "path": fetched.address.path, "ref": fetched.authored.provenance.get("ref", ""),
            "commit": fetched.commit, "extension": manifest.id, "version": manifest.version, "pins": _pins(authored),
            "descriptor": submission.canonical_descriptor(manifest), "screen": consent_screen(manifest, decision),
            "source": _file_view(authored.code), "test": _file_view(authored.test_code), "checks": checks,
            "installed": record and {"version": record.version, "package_hash": record.package_hash},
            "provenance": submission.provenance_line(authored.provenance)}


class GitAddressBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    url: StrictStr = Field(min_length=1, max_length=400)
    ref: StrictStr = Field(default="", max_length=200)
    path: StrictStr = Field(default="", max_length=256)
    #: The approved source that lists it (H356); then ``ref`` is the commit the source is approved at.
    source: StrictStr = Field(default="", max_length=40)


def _vouched(source: str, url: str, commit: str, path: str) -> dict:
    from agents.core.extensions.catalog import vouched

    return vouched(source, url, commit, path) if source else {}


@router.post("/api/plugins/extension-packages/git/preview", dependencies=WRITE_GUARDS)
async def extension_git_preview(body: GitAddressBody):
    """Read an extension at a Git address and show it. Installs nothing and keeps nothing. It is a
    POST because it leaves the machine, which a page from another site must not make it do."""
    from agents.core.extensions.catalog import SourceRefused
    from agents.core.extensions.git_read import GitRefused
    from agents.core.extensions.git_source import parse_address
    from agents.core.extensions.lifecycle import LifecycleRefused, opened
    from agents.core.extensions.submission import SubmissionError

    orch = get_orch()
    acquisition = getattr(orch, "acquisition", None)
    try:
        opened(acquisition)         # nothing is fetched for a hub that could not install it
        listed = await asyncio.to_thread(_vouched, body.source, body.url, body.ref, body.path)
        fetched = await _fetched(orch, parse_address(body.url, body.ref, body.path), "extension review", provenance=listed)
        return nocache_json({"ok": True, "source_name": body.source, **await asyncio.to_thread(_review, fetched, acquisition)})
    except (LifecycleRefused, SourceRefused) as exc:
        return _refused(exc)
    except (GitRefused, SubmissionError) as exc:
        return _refused(exc, 422)


class Pins(BaseModel):
    """The sha256 of everything that was shown."""

    model_config = ConfigDict(extra="forbid", strict=True)
    declared_digest: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    descriptor_sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    source_sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    test_sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")


class GitInstallBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    url: StrictStr = Field(min_length=1, max_length=400)
    commit: StrictStr = Field(pattern=r"^[0-9a-f]{40}$")
    path: StrictStr = Field(default="", max_length=256)
    #: The branch or tag the owner named, so that an update asks for the same one. The commit decides.
    ref: StrictStr = Field(default="", max_length=200)
    source: StrictStr = Field(default="", max_length=40)
    pins: Pins
    updates: StrictStr | None = Field(default=None, min_length=1, max_length=64)
    #: As for ``extensions/install`` (H571): the signed pack it is a member of, and the publisher's key.
    pack: StrictStr | None = Field(default=None, max_length=1024 * 1024)
    publisher: StrictStr | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


@router.post("/api/plugins/extension-packages/git/install", dependencies=WRITE_GUARDS)
async def extension_git_install(body: GitInstallBody):
    """Queue the install card of exactly what a preview showed: the same commit, read again, with the
    same digests. The rest is the author's path: static checks, sandbox, card, signing."""
    from agents.core.extensions.catalog import SourceRefused
    from agents.core.extensions.git_read import COMMIT, GitRefused
    from agents.core.extensions.git_source import parse_address, valid_ref
    from agents.core.extensions.lifecycle import LifecycleRefused, opened
    from agents.core.extensions.packs import _pins
    from agents.core.extensions.submission import SubmissionError, submit, vouch
    from agents.core.routers import plugins

    orch = get_orch()
    acquisition = getattr(orch, "acquisition", None)
    try:
        opened(acquisition)
        if not valid_ref(body.ref):
            raise GitRefused("invalid_git_address", "that is no name of a branch or a tag")
        named = {"ref": body.ref} if body.ref and COMMIT.fullmatch(body.ref) is None else {}
        named |= await asyncio.to_thread(_vouched, body.source, body.url, body.commit, body.path)
        fetched = await _fetched(orch, parse_address(body.url, body.commit, body.path), "extension install", provenance=named)
        if _pins(fetched.authored) != body.pins.model_dump():
            raise GitRefused("pin_mismatch", "that commit does not hold what you reviewed; nothing was asked for. Review it "
                                             "again")
        authored = await asyncio.to_thread(vouch, fetched.authored, body.pack, body.publisher)
        result = await submit(acquisition, authored, orch=orch, runner=plugins._extension_sandbox_runner(),
                              updates=body.updates)
    except (LifecycleRefused, SourceRefused) as exc:
        return _refused(exc)
    except (GitRefused, SubmissionError) as exc:
        return _refused(exc, 422)
    return nocache_json({"ok": True, **result, "commit": fetched.commit})


# ── H356: the owner's sources ───────────────────────────────────────────────────

SOURCE_PATTERN = r"^[a-z0-9][a-z0-9-]{0,39}$"


@router.get("/api/plugins/extension-sources", dependencies=[Depends(admin_guard)])
async def extension_sources(q: str = Query("", max_length=100), source: str = Query("", max_length=40),
                            limit: int = Query(50, ge=1, le=100)):
    """The owner's sources and what the approved ones offer for *q*. Reads only what is kept here."""
    from agents.core.extensions import catalog

    orch = get_orch()
    try:
        sources = await asyncio.to_thread(catalog.listing, orch)
        found = await asyncio.to_thread(catalog.search, q, source=source, limit=limit)
    except catalog.SourceRefused as exc:
        return _refused(exc)
    return nocache_json({"notice": catalog.NOTICE, "sources": sources, "results": found})


class SourceBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    url: StrictStr = Field(min_length=1, max_length=400)
    ref: StrictStr = Field(default="", max_length=200)
    path: StrictStr = Field(default="", max_length=256)
    #: What the owner calls it; the last part of the address when he does not say.
    name: StrictStr = Field(default="", max_length=40)


async def _ask_for_source(orch, name: str, address):
    from agents.core.extensions import catalog
    from agents.core.extensions.git_read import GitRefused

    try:
        async with asyncio.timeout(GIT_SECONDS), _asking(orch, address.host, "extension source reading") as ask:
            row = await catalog.read_index(address, ask)
        result = await asyncio.to_thread(catalog.request_add, orch, name, row)
    except TimeoutError:
        raise GitRefused("git_unreachable", f"{address.host} took longer than {int(GIT_SECONDS)} seconds") from None
    return nocache_json({"ok": True, **result, "notice": catalog.NOTICE}, status_code=202 if result["changed"] else 200)


@router.post("/api/plugins/extension-sources", dependencies=WRITE_GUARDS)
async def extension_source_add(body: SourceBody):
    """Read which extensions a repository holds and queue the card that lists them. Nothing is offered
    before a person accepts it."""
    import re

    from agents.core.extensions.catalog import SOURCE_NAME, SourceRefused
    from agents.core.extensions.git_read import GitRefused
    from agents.core.extensions.git_source import parse_address

    try:
        address = parse_address(body.url, body.ref, body.path)
        name = body.name or re.sub(r"[^a-z0-9]+", "-", address.url.rsplit("/", 1)[1].removesuffix(".git").lower()).strip("-")[:40]
        if SOURCE_NAME.fullmatch(name) is None:
            raise SourceRefused("invalid_source_name", "a source is named with small letters, digits and -, at most 40 of them")
        return await _ask_for_source(get_orch(), name, address)
    except SourceRefused as exc:
        return _refused(exc)
    except GitRefused as exc:
        return _refused(exc, 422)


@router.post("/api/plugins/extension-sources/{name}/refresh", dependencies=WRITE_GUARDS)
async def extension_source_refresh(name: str = Path(pattern=SOURCE_PATTERN)):
    """Ask the repository of a source for a newer commit. A newer one is a card; the approved one stays
    until it is accepted."""
    from agents.core.extensions.catalog import SourceRefused, address_of
    from agents.core.extensions.git_read import GitRefused

    try:
        return await _ask_for_source(get_orch(), name, await asyncio.to_thread(address_of, name))
    except SourceRefused as exc:
        return _refused(exc)
    except GitRefused as exc:
        return _refused(exc, 422)


@router.delete("/api/plugins/extension-sources/{name}", dependencies=WRITE_GUARDS)
async def extension_source_remove(name: str = Path(pattern=SOURCE_PATTERN)):
    """Take a source off the list, its waiting card with it. Installed extensions stay."""
    from agents.core.extensions import catalog

    try:
        return nocache_json({"ok": True, **await asyncio.to_thread(catalog.remove, get_orch(), name)})
    except catalog.SourceRefused as exc:
        return _refused(exc)
