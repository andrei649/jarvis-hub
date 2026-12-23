"""H062 — ``channel_send``: the model addresses a channel by the name the owner gave it.

Only a declared ``#name`` can be addressed, never a chat id, and every call is an approval
card: nothing leaves before the owner accepts it. The card holds the chat the name meant when
it was made; a name that means another chat by the time it is accepted is refused, so an
approval cannot be redirected. The card shows that chat and the whole text
(``dry_run.outgoing_message``), which is why the text is bounded to what one card can hold.
The send is the one ``nerva send`` uses, with the same rate
limit, masking, audit row and copy in the conversation it reached.
"""

from __future__ import annotations

from typing import Any

from . import directory
from .outbound import resolve_target, send_to_target
from .outbound_safety import is_silence, sanitize_text

TOOL_NAME = "channel_send"
#: In UTF-16 units, as Telegram counts: a longer text would be cut on the owner's card.
MAX_TEXT_UNITS = 3_000
_DESCRIPTION = ("Send a text message to one of the owner's named channels, such as #dev. "
                "Every message waits for the owner's approval before it is sent.")


def _refuse(reason: str):
    from ..tool_rpc import ToolRPCValidationError

    return ToolRPCValidationError(reason)


def register_channel_send_tool(server: Any, orch: Any) -> str:
    """Register the tool. It is offered only while the owner has named a channel."""
    def named() -> list[str]:
        return [name for name in directory.names(getattr(orch, "get_setting", None)) if name != directory.HOME]

    def preflight(args: dict) -> dict:
        """Bind the name to its chat for the card, and check it again before the send."""
        channel, text = args.get("channel"), args.get("text")
        if set(args) - {"channel", "text", "destination"} or not isinstance(channel, str) \
                or not isinstance(text, str):
            raise _refuse("bad_args")
        text = sanitize_text(text).strip()     # the card holds the words as they will leave
        if not text or is_silence(text) or len(text.encode("utf-16-le", "surrogatepass")) > 2 * MAX_TEXT_UNITS:
            raise _refuse("bad_args")
        name = directory.normalize_name(channel)
        if name not in named():
            raise _refuse("unknown_channel_name")
        target, _reason = resolve_target(orch, f"#{name}")
        if target is None:
            raise _refuse("channel_unavailable")
        address = directory.resolve(orch.get_setting, name).address
        if args.get("destination", address) != address:
            raise _refuse("channel_moved")
        return {"channel": f"#{name}", "text": text, "destination": address}

    async def send(args: dict) -> dict:
        from ..llm.hybrid_router import LOCAL_ONLY_AGENTS
        from ..tool_rpc import current_tool_actor

        # A strictly local agent's words must not join a conversation a cloud model may answer.
        result = await send_to_target(orch, args["channel"], args["text"], source="agent",
                                      mirror=current_tool_actor() not in LOCAL_ONLY_AGENTS)
        # Raised, not returned: the approved task must end as failed when nothing arrived.
        if not result.get("ok"):
            raise RuntimeError(str(result.get("reason") or "not delivered"))
        return {"sent": True, "channel": args["channel"]}

    def label(args: dict) -> dict:
        """What the card's title adds. Never the text: titles are listed and spoken widely."""
        return {"notice": f"to {args['channel']} ({args['destination']})"}

    def overrides() -> dict:
        return {"properties": {"channel": {"enum": [f"#{name}" for name in named()]}}}

    server.register_tool(
        TOOL_NAME, send, gated=True, description=_DESCRIPTION, capability_id=f"tool:{TOOL_NAME}",
        input_schema={
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "A named channel, such as #dev."},
                "text": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT_UNITS},
            },
            "required": ["channel", "text"],
            "additionalProperties": False,
        },
        preflight=preflight, classifier=label, visible=lambda: bool(named()), schema_overrides=overrides, max_result_bytes=2_000)
    return TOOL_NAME


__all__ = ["TOOL_NAME", "register_channel_send_tool"]
