"""Owner Chat tool for reviewing a scheduled job before it can run."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

from .capability_manifests import RollbackContract

TOOL_NAME = "propose_job"
REVIEW = "Review in Chat → Options → Scheduled jobs, or send /suggestions. Nothing is scheduled until you approve it. Results stay in Jobs."
ROLLBACK = RollbackContract(
    mode="cancel",
    description="The pending proposal can be rejected in Chat → Options → Scheduled jobs; no job is armed before approval.",
)
logger = logging.getLogger("jarvis.job_proposal_tool")


def _schema(catalog: list[dict]) -> dict:
    from .autonomy.jobs_proposals import CHANGES

    fields = {field["key"]: field for item in catalog for field in item["fields"]}
    properties = {}
    for key, field in fields.items():
        value = {"type": "number" if field["type"] == "number" else "string",
                 "description": field["label"]}
        if field["type"] == "number":
            value["minimum"] = field.get("minimum", 0)
        elif field["type"] == "enum":
            value["enum"] = list(field["options"])
        elif field["type"] == "time":
            value["description"] += ", HH:MM on the 24-hour clock"
        elif field["type"] == "weekdays":
            value["description"] += f", from {','.join(field['options'])}, daily, weekdays or weekends"
        else:
            value["maxLength"] = field.get("max_length", 500)
        properties[key] = value
    return {
        "type": "object",
        "properties": {
            "blueprint": {"type": "string", "enum": [item["id"] for item in catalog],
                          "description": "For a new job, choose an existing Scheduled jobs blueprint."},
            "params": {"type": "object", "properties": properties,
                       "additionalProperties": False,
                       "description": "For a new job, use only fields supported by the selected blueprint; supply its required fields. "
                                      "Give schedule_text, or time and days, never both."},
            "operation": {"type": "string", "enum": list(CHANGES),
                          "description": "For an existing job, request this for owner review; run means one run now."},
            "job": {"type": "string", "description": "Exact existing job name or ID; required with operation."},
            "changes": {"type": "object", "properties": {
                key: {"type": "string"} for key in ("name", "schedule_text", "message", "prompt")},
                "additionalProperties": False,
                "description": "For edit, supply one or more changed fields. Otherwise omit."},
        },
        "additionalProperties": False,
    }


def register_job_proposal_tool(server: Any, *, runner: Callable[[], Any]) -> str:
    """Register a proposal-only model tool; the current turn is checked again on call."""
    from .action_origin import current_action_origin
    from .autonomy.jobs import blueprint_catalog, instantiate_blueprint
    from .autonomy.jobs_proposals import CHANGES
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
        if not isinstance(args, dict):
            return {"ok": False, "reason": "job_proposal_bad_args"}
        change = "operation" in args
        if change:
            operation, job, changes = args.get("operation"), args.get("job"), args.get("changes", {})
            if (not {"operation", "job"} <= args.keys() or set(args) - {"operation", "job", "changes"}
                    or operation not in CHANGES or not isinstance(job, str) or not job.strip()
                    or not isinstance(changes, dict) or set(changes) - {"name", "schedule_text", "message", "prompt"}
                    or any(not isinstance(value, str) for value in changes.values())
                    or (operation != "edit" and changes) or (operation == "edit" and not changes)):
                return {"ok": False, "reason": "job_proposal_bad_args"}
        else:
            if (set(args) != {"blueprint", "params"} or not isinstance(args["blueprint"], str)
                    or not isinstance(args["params"], dict)):
                return {"ok": False, "reason": "job_proposal_bad_args"}
            blueprint, params = args["blueprint"], args["params"]
            try:
                instantiate_blueprint(blueprint, params)
            except (ValueError, TypeError) as exc:
                return {"ok": False, "reason": "job_proposal_invalid", "detail": str(exc)}
        target = runner()
        method = "propose_change" if change else "propose"
        if target is None or not callable(getattr(target, method, None)):
            return {"ok": False, "reason": "job_proposals_unavailable"}
        actor = current_tool_actor()
        if not actor:
            return {"ok": False, "reason": "job_proposal_actor_unavailable"}
        try:
            if change:
                proposal = await asyncio.to_thread(target.propose_change, operation, job, changes, agent=actor)
            else:
                proposal = await asyncio.to_thread(target.propose, blueprint, params, agent=actor)
        except ValueError as exc:
            detail = getattr(exc, "public_reason", None) if change else str(exc)
            return {"ok": False, "reason": "job_proposal_refused",
                    "detail": detail if isinstance(detail, str) else "The requested change could not be proposed."}
        except Exception:
            logger.warning("job proposal unavailable", exc_info=True)
            return {"ok": False, "reason": "job_proposals_unavailable"}
        if change:
            return {"ok": True, "proposal": {"id": proposal["id"], "operation": operation},
                    "applied": False, "review": REVIEW}
        return {"ok": True, "proposal": proposal, "scheduled": False, "review": REVIEW}

    server.register_tool(
        TOOL_NAME, _handle, gated=False,
        description=("Propose a new scheduled job with blueprint and params, or request an edit, pause, resume, "
                     "removal or one run now of an existing job with operation and its exact name or ID. Only "
                     "edit takes changes. Every request waits for owner review and does not apply or run a job. "
                     "The owner reviews it in Chat → Options → Scheduled jobs, or with /suggestions; results stay in Jobs. "
                     + descriptions),
        input_schema=_schema(catalog), capability_id="tool:propose_job",
        parallel_safe=False, risk="reversible", rollback=ROLLBACK,
        visible=_visible,
    )
    return TOOL_NAME
