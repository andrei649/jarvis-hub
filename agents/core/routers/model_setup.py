"""Model setup endpoints (model-setup slice) — the zero-key first-value surface.

``GET /api/onboarding/model-plan`` reads what the box is and which local model
the tier table suggests (spec-based, never benchmarked), whether a loopback
Ollama is present and whether the pick is already installed.

``POST /api/onboarding/model-pull`` is the only mutating route and it is
default-off: it refuses until ``JARVIS_MODEL_PULL``, ``JARVIS_UNIFIED_ACTION_API`` and
``JARVIS_ACTION_KERNEL`` are on, naming each one that is not. Then the pull crosses the O27 unified action facade
(``action:model.pull``) with the Action Kernel as its authorizer — the router
holds no authority of its own. Kernel refusals answer 403 so the HUD's failure
sink records them; a QUEUE puts one card in the approval queue and answers 202 with
its ``task_id``, and the download starts when the owner accepts it there.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from agents.core.routers._deps import user_guard
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["onboarding"])

_service = None


def _ollama_url() -> str:
    """The Ollama the hub's router talks to: the environment's address before the saved one."""
    from agents.core import settings_db
    from agents.core.env_config import env_str
    from agents.core.llm.model_setup import DEFAULT_OLLAMA_URL

    value = env_str("JARVIS_OLLAMA_URL") or settings_db.get_value("llm", "ollama_url", DEFAULT_OLLAMA_URL)
    return str(value or "").strip() or DEFAULT_OLLAMA_URL


def _max_gb() -> float:
    from agents.core import safe_mode
    from agents.core.llm.model_setup import MODEL_PULL_MAX_GB_DEFAULT

    # H490: in safe mode the stricter of the owner's cap and the shipped one.
    return safe_mode.get_value("llm", "model_pull_max_gb", MODEL_PULL_MAX_GB_DEFAULT)


def _get_service():
    global _service
    if _service is None:
        from agents.core.llm.model_setup import ModelSetupService

        _service = ModelSetupService(ollama_url=_ollama_url, max_gb=_max_gb)
    return _service


def _switches() -> list[tuple[str, str, bool]]:
    """What a download needs, in the order it is refused for: variable, reason, whether it is on."""
    from agents.core.env_config import env_flag
    from agents.core.kernel.flags import kernel_enabled, unified_action_api_enabled
    from agents.core.llm.model_setup import MODEL_PULL_ENV

    return [(MODEL_PULL_ENV, "model_pull_disabled", env_flag(MODEL_PULL_ENV)),
            ("JARVIS_UNIFIED_ACTION_API", "unified_action_api_disabled", unified_action_api_enabled()),
            ("JARVIS_ACTION_KERNEL", "action_kernel_disabled", kernel_enabled())]


def switched_off() -> str | None:
    """Which of the switches a pull needs is off, or None: an accepted card reads them again."""
    return next((reason for _name, reason, on in _switches() if not on), None)


def _missing() -> list[str]:
    return [name for name, _reason, on in _switches() if not on]


async def _ask_owner(service, model: str) -> dict:
    """The kernel wants a person to decide. A pull that cannot start gets no card."""
    from agents.core.app_state import get_orch
    from agents.core.llm.model_setup import request_approval

    url, max_bytes = service.ollama_url(), service.max_bytes()
    settled = await service.nothing_to_pull(model, url, max_bytes)
    if settled is not None:
        return {"status": "completed" if settled.get("ok") else "failed",
                "ok": bool(settled.get("ok")), "reason": settled.get("reason", ""), "output": settled}
    asked = request_approval(get_orch(), model=model, url=url, max_bytes=max_bytes)
    if "pending" in asked:
        return {"status": "queued", "task_id": asked["pending"]}
    return {"status": "failed", "reason": asked["refused"],
            **({"detail": asked["detail"]} if asked.get("detail") else {}),
            **({"task_id": asked["task_id"]} if "task_id" in asked else {})}


def _build_api(service):
    """Request-scoped facade: the kernel hook is the authorizer, never the router."""
    from agents.core.app_state import get_orch
    from agents.core.capability_actions import CapabilityActionAPI
    from agents.core.capability_manifests import ACTION_CAPABILITY_MANIFESTS
    from agents.core.kernel.binding import make_action_kernel
    from agents.core.llm.model_setup import MODEL_PULL_CAPABILITY_ID

    orch = get_orch()
    api = CapabilityActionAPI(
        authorizer=make_action_kernel(orch) if orch else None,
        manifests=list(ACTION_CAPABILITY_MANIFESTS.values()),
    )
    api.register(MODEL_PULL_CAPABILITY_ID, service.handle_pull)
    return api


class ModelPullBody(BaseModel):
    # Empty → the recommendation for this box. Validated again by the contract.
    model: str | None = Field(None, max_length=200)


@router.get("/api/onboarding/model-plan", dependencies=[Depends(user_guard)])
async def model_plan():
    """Hardware → tier → model, Ollama presence, and the current pull job."""
    from agents.core.app_state import get_orch
    from agents.core.llm.model_setup import waiting_pull

    plan = await _get_service().plan(missing=_missing())
    plan["pull"]["waiting"] = waiting_pull(get_orch())
    return nocache_json(plan)


@router.post("/api/onboarding/model-pull", dependencies=[Depends(user_guard)])
async def model_pull(body: ModelPullBody):
    """Pull the recommended (or a named) model through the governed facade."""
    from agents.core.capability_actions import PerformContext
    from agents.core.llm.model_setup import (
        MODEL_PULL_CAPABILITY_ID,
        how_to_allow,
        recommend_model,
        valid_model_tag,
    )

    service = _get_service()
    if reason := switched_off():
        return nocache_json({
            "ok": False, "enabled": False, "status": "disabled",
            "reason": reason,
            "hint": how_to_allow(_missing()),
        })
    model = (body.model or "").strip() or recommend_model(service.hardware())["model"]
    if not valid_model_tag(model):
        return nocache_json({"ok": False, "enabled": True, "status": "refused",
                             "reason": "invalid_model_tag"}, status_code=422)
    api = _build_api(service)
    result = await api.perform(
        MODEL_PULL_CAPABILITY_ID,
        {"model": model, "url": service.ollama_url(), "max_bytes": service.max_bytes()},
        PerformContext(agent="jarvis", title=f"pull local model {model}", origin="user"),
    )
    output = result.output if isinstance(result.output, dict) else None
    payload = {
        "ok": result.status == "completed" and bool(output and output.get("ok")),
        "enabled": True,
        "status": result.status,
        "reason": result.reason or (output or {}).get("reason", ""),
        "model": model,
        "output": output,
    }
    if result.card is not None:
        payload["card"] = result.card
    if result.status == "queued":
        payload.update(await _ask_owner(service, model))
    status = payload["status"]
    if status == "refused":
        code = 403
    elif status == "queued":
        code = 202
    elif status == "failed" and result.status == "queued":
        code = 409      # nothing was asked and nothing was downloaded; ``reason`` says why
    elif status in ("disabled", "completed"):
        code = 200
    else:
        code = 500
    return nocache_json(payload, status_code=code)
