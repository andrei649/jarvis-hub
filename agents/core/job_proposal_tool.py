"""Owner Chat tool for reviewing a scheduled job before it can run."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from .capability_manifests import RollbackContract

TOOL_NAME = "propose_job"
REVIEW = "Review in Chat → Options → Scheduled jobs. Nothing is scheduled until you approve it. Results stay in Jobs."
ROLLBACK = RollbackContract(
    mode="cancel",
    description="The pending proposal can be rejected in Chat → Options → Scheduled jobs; no job is armed before approval.",
)
logger = logging.getLogger("jarvis.job_proposal_tool")


def _schema(catalog: list[dict]) -> dict:
    fields = {field["key"]: field for item in catalog for field in item["fields"]}
    properties = {}
    for key, field in fields.items():
        value = {"type": "number" if field["type"] == "number" else "string",
                 "description": field["label"]}
        if field["type"] == "number":
            value["minimum"] = field.get("minimum", 0)
        else:
            value["maxLength"] = field.get("max_length", 500)
        properties[key] = value
    return {
        "type": "object",
        "properties": {
            "blueprint": {"type": "string", "enum": [item["id"] for item in catalog],
                          "description": "Choose an existing Scheduled jobs blueprint."},
            "params": {"type": "object", "properties": properties,
                       "additionalProperties": False,
                       "description": "Use only fields supported by the selected blueprint; its required fields must be supplied."},
        },
        "required": ["blueprint", "params"],
        "additionalProperties": False,
    }


def register_job_proposal_tool(server: Any, *, runner: Callable[[], Any]) -> str:
    """Register a proposal-only model tool; the current turn is checked again on call."""
    from .action_origin import current_action_origin
    from .autonomy.jobs import blueprint_catalog, instantiate_blueprint
    from .orchestrator import current_principal
    from .security.taint import is_untrusted_source
    from .tool_profiles import classify_turn
    from .tool_rpc import current_tool_actor, current_tool_turn

    catalog = blueprint_catalog()
    descriptions = "; ".join(
        f"{item['id']}: {item['description']} Parameters: {', '.join(item['params']) or 'none'}"
        for item in catalog
    )

    def _owner_context() -> bool:
        try:
            principal = current_principal()
            origin = current_action_origin()
            return (principal.channel.strip().lower() == "web" and principal.admin is True
                    and classify_turn(principal, origin).key == "operator/owner"
                    and not is_untrusted_source(origin))
        except Exception:
            return False

    def _visible() -> bool:
        if not _owner_context():
            return False
        target = runner()
        return target is not None and callable(getattr(target, "propose", None))

    async def _handle(args: dict) -> dict:
        if not _owner_context() or current_tool_turn() is None:
            return {"ok": False, "reason": "job_proposal_owner_chat_only"}
        if (set(args) != {"blueprint", "params"} or not isinstance(args["blueprint"], str)
                or not isinstance(args["params"], dict)):
            return {"ok": False, "reason": "job_proposal_bad_args"}
        blueprint, params = args["blueprint"], args["params"]
        try:
            instantiate_blueprint(blueprint, params)
        except (ValueError, TypeError) as exc:
            return {"ok": False, "reason": "job_proposal_invalid", "detail": str(exc)}
        target = runner()
        if target is None or not callable(getattr(target, "propose", None)):
            return {"ok": False, "reason": "job_proposals_unavailable"}
        actor = current_tool_actor()
        if not actor:
            return {"ok": False, "reason": "job_proposal_actor_unavailable"}
        try:
            proposal = await asyncio.to_thread(target.propose, blueprint, params, agent=actor)
        except ValueError as exc:
            return {"ok": False, "reason": "job_proposal_refused", "detail": str(exc)}
        except Exception:
            logger.warning("job proposal unavailable", exc_info=True)
            return {"ok": False, "reason": "job_proposals_unavailable"}
        return {"ok": True, "proposal": proposal, "scheduled": False, "review": REVIEW}

    server.register_tool(
        TOOL_NAME, _handle, gated=False,
        description=("Propose a scheduled job for the owner to review. It does not create, arm or run a job. "
                     "The owner reviews it in Chat → Options → Scheduled jobs; results stay in Jobs. "
                     + descriptions),
        input_schema=_schema(catalog), capability_id="tool:propose_job",
        parallel_safe=False, risk="reversible", rollback=ROLLBACK,
        visible=_visible,
    )
    return TOOL_NAME
