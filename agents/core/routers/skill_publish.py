"""H352 — publish an approved catalog skill to a GitHub repository, and take it back.

``GET /api/skills/publishing`` lists the publish targets and what went there. A new target,
a publication and taking one back each queue an approval card (202) and send nothing;
``refresh`` asks GitHub what the repository's people decided. The rules are in
``skills/publish_targets.py`` and ``skills/remote_publish.py``.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Depends, Path
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agents.core.app_state import get_orch
from agents.core.skills import publish_targets, remote_publish
from agents.core.skills.marketplace import BrokerOnlyInstall, StaleMarketplaceRevision
from agents.core.web_helpers import nocache_json

from ._deps import admin_guard
from .skill_setup import WRITE_GUARDS, _QuietRoute, _unavailable
from .skill_taps import TAP_PATTERN

logger = logging.getLogger("jarvis.routers.skill_publish")

router = APIRouter(route_class=_QuietRoute, tags=["skills"])
PUBLICATION_PATTERN = r"^[0-9a-f]{12}$"

_STATUS = {
    "not_found": 404, "unknown_target": 404, "invalid_repo": 422, "invalid_branch": 422, "invalid_path": 422,
    "invalid_key_name": 422, "invalid_name": 422, "odd_package": 422, "no_licence": 422, "too_large": 413,
    "scan_dangerous": 403, "holds_key": 403, "egress_denied": 403, "marketplace_unavailable": 503,
    "approval_queue_unavailable": 503, "approval_queue_refused": 503, "unknown_kind": 503, "no_answer": 502,
    "bad_answer": 502, "reply_too_large": 502, "refused_there": 502, "key_refused": 502, "not_found_there": 502,
    "repository_moved": 502, "empty_repository": 502,
}


async def _answer(work, *args, status: int = 200, **kwargs):
    """Run *work* (blocking, or a coroutine function) and turn a refusal into its answer."""
    orch = get_orch()
    if not orch or getattr(orch, "marketplace", None) is None:
        return _unavailable()
    try:
        if asyncio.iscoroutinefunction(work):
            result = await work(orch, *args, **kwargs)
        else:
            result = await asyncio.to_thread(work, orch, *args, **kwargs)
        return nocache_json(result, status_code=status)
    except publish_targets.PublishRefused as exc:
        return nocache_json(exc.as_dict(), status_code=_STATUS.get(exc.code, 409))
    except StaleMarketplaceRevision:
        return nocache_json({"error": "revision_changed"}, status_code=409)
    except BrokerOnlyInstall:
        return nocache_json({"error": "broker_only", "detail": "an acquired package runs only through the sandbox "
                                                               "broker and is not published"}, status_code=409)
    except FileNotFoundError:
        return nocache_json({"error": "not_found", "detail": "no such skill in the catalog"}, status_code=404)
    except Exception:
        logger.exception("a skill publishing request failed")
        return nocache_json({"error": "internal error"}, status_code=500)


def _overview(orch) -> dict:
    return {"targets": publish_targets.targets(orch),
            "publications": [remote_publish.public(row) for row in publish_targets.publications(orch)]}


@router.get("/api/skills/publishing", dependencies=[Depends(admin_guard)])
async def publishing() -> JSONResponse:
    return await _answer(_overview)


class TargetBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repo: StrictStr = Field(min_length=3, max_length=201)
    base: StrictStr = Field(default="main", min_length=1, max_length=100)
    path: StrictStr = Field(default="skills", min_length=1, max_length=256)
    key_name: StrictStr = Field(default=publish_targets.DEFAULT_KEY, min_length=1, max_length=64)


@router.post("/api/skills/publishing/targets", dependencies=WRITE_GUARDS)
async def publishing_target_add(body: TargetBody) -> JSONResponse:
    """Queue the card that allows publishing to one repository."""
    def ask(orch):
        asked = publish_targets.request_target(orch, repo=body.repo, base=body.base, path=body.path,
                                               key_name=body.key_name)
        return {"ok": True, "status": "pending_approval", "task_id": asked["pending"], "target": asked["target"]}

    return await _answer(ask, status=202)


@router.delete("/api/skills/publishing/targets/{target_id}", dependencies=WRITE_GUARDS)
async def publishing_target_remove(target_id: str = Path(pattern=TAP_PATTERN)) -> JSONResponse:
    return await _answer(lambda orch: {"ok": True, **publish_targets.remove_target(orch, target_id)})


class PublishBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: StrictStr = Field(min_length=1, max_length=200)
    target: StrictStr = Field(pattern=TAP_PATTERN)
    #: The catalog revision the owner approved and looked at.
    expected_revision: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")


def _asked(result: dict) -> dict:
    return {"ok": True, "status": "pending_approval", "task_id": result.pop("pending"), **result}


@router.post("/api/skills/publishing/publish", dependencies=WRITE_GUARDS)
async def publishing_publish(body: PublishBody) -> JSONResponse:
    """Queue the card that opens one pull request with this approved package."""
    return await _answer(lambda orch: _asked(remote_publish.request(
        orch, name=body.name, target=body.target, expected_revision=body.expected_revision)), status=202)


@router.post("/api/skills/publishing/{publication}/refresh", dependencies=WRITE_GUARDS)
async def publishing_refresh(publication: str = Path(pattern=PUBLICATION_PATTERN)) -> JSONResponse:
    """What the repository's people decided about one pull request."""
    async def ask(orch):
        return {"ok": True, "publication": await remote_publish.refresh(orch, publication)}

    return await _answer(ask)


@router.post("/api/skills/publishing/{publication}/rollback", dependencies=WRITE_GUARDS)
async def publishing_rollback(publication: str = Path(pattern=PUBLICATION_PATTERN)) -> JSONResponse:
    """Queue the card that takes a publication back: close it while open, restore once merged."""
    return await _answer(lambda orch: _asked(remote_publish.roll_back(orch, publication)), status=202)
