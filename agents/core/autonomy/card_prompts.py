"""Requests in the owner's Telegram chat: shown whole, then approved (H487 / H065).

A task the owner must decide is already pushed there; a tool card (an MCP server's question,
an older browser step, a client's request) only waited in the hub. With
``autonomy.telegram_tool_cards`` on, one is announced the same way: through the delivery
broker, inside the same interrupt budget, to the owner's chat only.

The announcement names who asks, for which tool, and what happens unanswered; never the
arguments. **Show request** puts the whole request in that chat because the owner asked for
it there, and only that message carries **Approve**, bound to the exact text shown
(``approval_contract.scope_code``). Every tap is checked against the owner like a task card's
and answered beside the chat's running turn, which may be the one waiting.

The card of a queued task (``inbox.build_decision_card``) has the same **Show request**
button and the same one way to approve; its Deny and Defer stay the inbox's own.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from ..owner_language import say
from . import approval_contract as contract
from .decision_reasons import Responder
from .inbox import CALLBACK_PREFIX

logger = logging.getLogger("jarvis.autonomy.card_prompts")

SETTING = "autonomy.telegram_tool_cards"
PREFIX = "apc"
_DATA = re.compile(r"\Aapc:([0-9a-f]{12}|[1-9][0-9]{0,17}):(s|r|a:[0-9a-f]{6})\Z")


def parse_card_callback(data: object) -> tuple[str, str, str | None] | None:
    """``(request id, "show" | "deny" | "approve", code)`` for one of these buttons, else None."""
    match = _DATA.fullmatch(data) if type(data) is str else None
    if match is None:
        return None
    verb, _, code = match.group(2).partition(":")
    return match.group(1), {"s": "show", "r": "deny", "a": "approve"}[verb], code or None


def announcement(card: dict) -> dict:
    """The pushed card: no argument and no summary, which may quote one."""
    ref = card["ref"]
    tool, asked = contract.one_line(card["tool"], 80), contract.one_line(card["agent"] or say("unknown", "necunoscut"), 80)
    return {"text": "\n".join((
        say(f"Request {ref} waits for you.", f"Cererea {ref} te așteaptă."),
        say(f"Tool: {tool}. Asked by: {asked}.", f"Instrument: {tool}. Cerută de: {asked}."),
        contract.expiry_text(card))),
        "reply_markup": {"inline_keyboard": [[
            {"text": say("Show request", "Arată cererea"), "callback_data": f"{PREFIX}:{ref}:s"},
            {"text": say("Deny", "Refuză"), "callback_data": f"{PREFIX}:{ref}:r"}]]}}


class ToolCardPrompts:
    def __init__(self, coordinator: Any):
        self._coordinator = coordinator
        self._orch = coordinator._orch
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: set[asyncio.Task] = set()

    def install(self, channel: Any) -> None:
        channel.on_card_callback = self.on_callback
        queue = getattr(self._orch, "action_approvals", None)
        if queue is not None:
            queue.on_request = self.on_request
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

    def _enabled(self) -> bool:
        return self._orch.get_setting(SETTING, False) is True

    def on_request(self, item: dict) -> None:
        """A card was stored, on whatever thread: hand its announcement to the hub's loop."""
        from .action_approvals import REVIEW_TOOLS

        loop = self._loop
        if (str(item.get("tool") or "").startswith(REVIEW_TOOLS) or not self._enabled()
                or loop is None or loop.is_closed() or not loop.is_running()):
            return
        loop.call_soon_threadsafe(self._start, str(item["id"]))

    def _start(self, ref: str) -> None:
        task = asyncio.get_running_loop().create_task(self._announce(ref))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _announce(self, ref: str) -> None:
        from ..channels.outbound import _owner_chat_id

        try:
            broker = getattr(getattr(self._orch, "autonomy", None), "delivery_broker", None)
            channel = self._coordinator._telegram_channel()
            owner = _owner_chat_id(self._orch, configured_owner=self._coordinator._owner_settings().get(
                "autonomy.owner_chat_id"))
            if broker is None or channel is None or not owner:
                return

            async def send() -> bool:
                card = contract.view(self._orch, ref)      # as it stands when it is sent
                if card is None or not card["waiting"] or not self._enabled():
                    return False
                return await channel.send_card(int(owner), announcement(card))

            await broker.dispatch(f"card-{ref}", "decision_push", send)
        except Exception:
            logger.warning("tool card %s could not be announced; it waits in the hub", ref, exc_info=True)

    async def on_callback(self, data: str, *, chat_id: Any, user_id: Any) -> str:
        """Answer one tap; the words for the tap's own notice."""
        parsed = parse_card_callback(data)
        if parsed is None or not self._coordinator._callback_is_owner(chat_id, user_id):
            return "Not applied."
        ref, verb, code = parsed
        card = contract.view(self._orch, ref)
        if card is None:
            return say("Not applied.", "Nu s-a aplicat.")
        if not card["waiting"]:
            return f"{say('Request', 'Cererea')} {ref} {contract.describe_answer(card)}."[:190]
        if verb == "show":
            return await self._show(card, chat_id)
        try:
            result = await contract.respond(self._orch, ref, verb == "approve",
                                            responder=Responder.telegram(user_id, chat_id),
                                            by="telegram", code=code)
        except contract.ContractError as exc:
            return str(exc)[:190]
        if not result["ok"]:
            return f"{say('Request', 'Cererea')} {ref} {contract.describe_answer(result['card'])}."[:190]
        return (say("Approved, once.", "Aprobată, o singură dată.") if verb == "approve"
                else say("Denied. It will not run.", "Refuzată. Nu va rula."))

    async def _show(self, card: dict, chat_id: Any) -> str:
        from ..approval_commands import request_text

        text, code = request_text(self._orch, card)
        if card["store"] == "task":
            # The inbox's own buttons: its Deny asks for the reason, as on the pushed card.
            row = [{"text": say("Deny", "Refuză"), "callback_data": f"{CALLBACK_PREFIX}:{card['ref']}:reject"}]
            if card["state"] != contract.DEFERRED:
                row.append({"text": say("Defer", "Amână"), "callback_data": f"{CALLBACK_PREFIX}:{card['ref']}:defer"})
        else:
            row = [{"text": say("Deny", "Refuză"), "callback_data": f"{PREFIX}:{card['ref']}:r"}]
        if code:
            row.insert(0, {"text": say("Approve once", "Aprobă o dată"), "callback_data": f"{PREFIX}:{card['ref']}:a:{code}"})
        # A request cut at Telegram's 4096 must not carry an Approve button.
        if contract._units(text) > 4096:
            return say("It is too long to show here. Read it in the hub.", "E prea lungă ca să fie arătată aici. Citește-o în hub.")
        sent = await self._coordinator._telegram_channel().send_card(
            chat_id, {"text": text, "link_preview_options": {"is_disabled": True},
                      "reply_markup": {"inline_keyboard": [row]}})
        return (say("Shown below.", "O vezi mai jos.") if sent
                else say("It could not be shown; nothing changed.", "Nu a putut fi arătată; nu s-a schimbat nimic."))


__all__ = ["PREFIX", "SETTING", "ToolCardPrompts", "announcement", "parse_card_callback"]
