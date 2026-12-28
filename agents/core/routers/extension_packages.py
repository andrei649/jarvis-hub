"""H028: the installed extensions, one by one: what each asked for against what it got, where it came
from, and how it goes away with everything that belongs to it.

``routers/plugins.py`` keeps the author's path in (install, consent, activate). These routes are the
owner's alone, and the ones that change something take a request from the hub's own page only. A
removal needs no approval card: it only takes away, and nothing of it runs from the first step on.

H148: an extension from a Git address. ``git/preview`` reads it and shows the code, installs nothing
and keeps nothing; ``git/install`` reads the same commit again, refuses anything but the bytes that
were shown, and hands them to the pipeline an author's folder takes, card included. Every request goes
through the kernel's ``plugin.egress`` gate to the one host of the address, which has to be public.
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
           "install_requests_unavailable": 503, "remove_incomplete": 503}


def _refused(exc, fallback: int = 409):
    return nocache_json({"ok": False, "reason": exc.reason, "detail": exc.detail},
                        status_code=_STATUS.get(exc.reason, fallback))


@router.get("/api/plugins/extension-packages", dependencies=[Depends(admin_guard)])
async def extension_packages():
    """The installed extensions, with what was left over from ones that are gone."""
    from agents.core.extensions import lifecycle

    acquisition = getattr(get_orch(), "acquisition", None)
    try:
        lifecycle.opened(acquisition)       # composed here, on the loop, never by two threads at once
        return nocache_json(await asyncio.to_thread(lifecycle.listing, acquisition))
    except lifecycle.LifecycleRefused as exc:
        return _refused(exc)


@router.get("/api/plugins/extension-packages/{extension_id}", dependencies=[Depends(admin_guard)])
async def extension_package(extension_id: str = Path(pattern=NAME_PATTERN)):
    """One installed extension: declared against granted, its signature, source and versions."""
    from agents.core.extensions import lifecycle

    acquisition = getattr(get_orch(), "acquisition", None)
    try:
        lifecycle.opened(acquisition)
        return nocache_json(await asyncio.to_thread(lifecycle.show, acquisition, extension_id))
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
    from agents.core.http_client import PluginEgressError, RequiredEgressHTTPClient, name_lookup_failed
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


@router.post("/api/plugins/extension-packages/git/preview", dependencies=WRITE_GUARDS)
async def extension_git_preview(body: GitAddressBody):
    """Read an extension at a Git address and show it. Installs nothing and keeps nothing. It is a
    POST because it leaves the machine, which a page from another site must not make it do."""
    from agents.core.extensions.git_read import GitRefused
    from agents.core.extensions.git_source import parse_address
    from agents.core.extensions.lifecycle import LifecycleRefused, opened
    from agents.core.extensions.submission import SubmissionError

    orch = get_orch()
    acquisition = getattr(orch, "acquisition", None)
    try:
        opened(acquisition)         # nothing is fetched for a hub that could not install it
        fetched = await _fetched(orch, parse_address(body.url, body.ref, body.path), "extension review")
        return nocache_json({"ok": True, **await asyncio.to_thread(_review, fetched, acquisition)})
    except LifecycleRefused as exc:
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
    pins: Pins
    updates: StrictStr | None = Field(default=None, min_length=1, max_length=64)


@router.post("/api/plugins/extension-packages/git/install", dependencies=WRITE_GUARDS)
async def extension_git_install(body: GitInstallBody):
    """Queue the install card of exactly what a preview showed: the same commit, read again, with the
    same digests. The rest is the author's path: static checks, sandbox, card, signing."""
    from agents.core.extensions.git_read import COMMIT, GitRefused
    from agents.core.extensions.git_source import parse_address, valid_ref
    from agents.core.extensions.lifecycle import LifecycleRefused, opened
    from agents.core.extensions.packs import _pins
    from agents.core.extensions.submission import SubmissionError, submit
    from agents.core.routers import plugins

    orch = get_orch()
    acquisition = getattr(orch, "acquisition", None)
    try:
        opened(acquisition)
        if not valid_ref(body.ref):
            raise GitRefused("invalid_git_address", "that is no name of a branch or a tag")
        named = {"ref": body.ref} if body.ref and COMMIT.fullmatch(body.ref) is None else {}
        fetched = await _fetched(orch, parse_address(body.url, body.commit, body.path), "extension install", provenance=named)
        if _pins(fetched.authored) != body.pins.model_dump():
            raise GitRefused("pin_mismatch", "that commit does not hold what you reviewed; nothing was asked for. Review it "
                                             "again")
        result = await submit(acquisition, fetched.authored, orch=orch, runner=plugins._extension_sandbox_runner(),
                              updates=body.updates)
    except LifecycleRefused as exc:
        return _refused(exc)
    except (GitRefused, SubmissionError) as exc:
        return _refused(exc, 422)
    return nocache_json({"ok": True, **result, "commit": fetched.commit})
