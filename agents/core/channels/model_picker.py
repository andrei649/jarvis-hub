"""H106: ``/model`` in a Telegram chat, as buttons: open a provider, turn the page, tap a model.

The list is the message box's own (``runtime_commands.message_models``), and a tap makes the choice
the typed ``/model <provider>:<model>`` makes, under the same checks, run again at the tap. A button
carries a random card name and a number, never a model name: the numbers mean the list as it was
shown. A choice that sends messages off this machine asks once more, with the provider and the price.

A list belongs to the owner who asked for it, to its message and to the conversation it was asked
in. It ends when it is used, closed, replaced by a newer one in the same chat, after
:data:`LASTS_S`, or with the hub's process; then a tap says so and changes nothing.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from .send_result import SendResult
from .session import shares_conversation

logger = logging.getLogger("jarvis.channels.model_picker")

PREFIX = "h106:"
PAGE = 8
LASTS_S = 15 * 60
MAX_CARDS = 64
MAX_CHOICES = 999
_DATA = re.compile(r"h106:([A-Za-z0-9_-]{16}):([a-z])([0-9]{0,3})\Z")
_BUTTON_CHARS = 48
_SENT_WAIT_S = 5.0
_NO_BUTTONS: dict = {"inline_keyboard": []}
AGAIN = "Send /model for a new list."


@dataclass(frozen=True, slots=True)
class Choice:
    provider: str
    model: str
    group: str
    about: str = ""

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"


@dataclass(frozen=True, slots=True)
class Tap:
    """What one tap did, for the transport: ``shown`` when the message is already as it should be."""

    applied: bool = False
    status: str = "rejected"
    notice: str = ""
    text: str = ""
    markup: dict | None = None
    #: The list is over: its last words have to reach the chat, in a new message if need be.
    settled: bool = False
    shown: bool = False
    prompt_id: str | None = None


@dataclass(eq=False, slots=True)
class ModelCard:
    choices: tuple[Choice, ...]
    session: str
    sender: str
    chat: str
    thread: str | None
    now: str = ""
    current: str = ""
    refused: tuple[str, ...] = ()
    token: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    made: float = field(default_factory=time.monotonic)
    source: Any = None
    message_id: int | None = None
    sent: asyncio.Event = field(default_factory=asyncio.Event)
    group: str | None = None
    asking: int | None = None
    asked: tuple[str, ...] = ()
    busy: bool = False

    # ── what it shows ───────────────────────────────────────────────

    @property
    def groups(self) -> list[str]:
        return list(dict.fromkeys(choice.group for choice in self.choices))

    @property
    def folded(self) -> bool:
        return len(self.choices) > PAGE and len(self.groups) > 1

    def _button(self, text: str, action: str) -> dict[str, str]:
        from .outbound_safety import sanitize_label

        cut = text if len(text) <= _BUTTON_CHARS else text[: _BUTTON_CHARS - 1] + "…"
        return {"text": sanitize_label(cut), "callback_data": f"{PREFIX}{self.token}:{action}"}

    def _last_row(self) -> list[dict[str, str]]:
        return [self._button("Let Nerva choose", "d"), self._button("Close", "x")]

    def providers(self) -> tuple[str, dict]:
        rows = []
        for number, group in enumerate(self.groups):
            count = sum(choice.group == group for choice in self.choices)
            rows.append([self._button(f"{group} ({count})", f"g{number}")])
        return (f"Choose where this conversation's model runs.{self._now_line()}",
                {"inline_keyboard": [*rows, self._last_row()]})

    def _now_line(self) -> str:
        return f"\nNow: {self.now}." if self.now else ""

    def page(self, number: int = 0) -> tuple[str, dict]:
        """One page of the open provider, or of the whole list when it is short. The text has each
        name in full, since a button shows only what fits on it."""
        shown = [(index, choice) for index, choice in enumerate(self.choices)
                 if self.group is None or choice.group == self.group]
        pages = max(1, -(-len(shown) // PAGE))
        number = min(max(0, number), pages - 1)
        lines, rows = [], []
        for place, (index, choice) in enumerate(shown[number * PAGE:(number + 1) * PAGE], number * PAGE + 1):
            here = choice.label == self.current
            lines.append(f"{place}. {choice.label}" + (f" ({choice.about})" if choice.about else "")
                         + (" ← in use here" if here else ""))
            rows.append([self._button(f"{'✓ ' if here else ''}{place}. {choice.model}", f"c{index}")])
        turn = ([self._button("‹ Previous", f"p{number - 1}")] if number else []) + (
            [self._button("Next ›", f"p{number + 1}")] if number + 1 < pages else [])
        if turn:
            rows.append(turn)
        if self.folded:
            rows.append([self._button("‹ Providers", "f")])
        head = "Tap a model for this conversation" + (f", {self.group}" if self.group else "") + (
            f" (page {number + 1} of {pages})" if pages > 1 else "")
        return (f"{head}.{self._now_line()}\n" + "\n".join(lines), {"inline_keyboard": [*rows, self._last_row()]})

    def first(self) -> tuple[str, dict]:
        text, markup = self.providers() if self.folded else self.page()
        return "\n".join([text, *self.refused]), markup

    def question(self, index: int, words: str) -> tuple[str, dict]:
        return words, {"inline_keyboard": [
            [self._button("Use it", f"y{index}")],
            [self._button("‹ Back to the list", "f" if self.folded else "p0"), self._button("Close", "x")]]}

    # ── sending it ──────────────────────────────────────────────────

    async def send(self, orch: Any, source: Any, response: Any, delivery: dict) -> SendResult:
        """The command's reply with the buttons on it. Without a receipt to tie them to, the words
        alone go out, and only when nothing of the card can have arrived."""
        from .manager import CardAttempt

        self.source, attempt = source, CardAttempt()
        place = {key: delivery[key] for key in ("chat_id", "message_thread_id") if delivery.get(key) is not None}
        orch.model_cards.show(self)
        try:
            receipt = await orch.channel_manager.send_pending_card(
                "telegram", str(response), self.first()[1], attempt=attempt, **place)
            if type(receipt) is int and receipt > 0:
                self.message_id = receipt
                return attempt.result if attempt.result is not None else SendResult.sent()
        finally:
            if self.message_id is None:
                orch.model_cards.drop(self)
            self.sent.set()
        if attempt.disposition in {"sent", "partial", "unknown", "skipped"}:
            return attempt.result if attempt.result is not None else SendResult.unconfirmed()
        return await orch.channel_manager.send("telegram", str(response), **place, voice=False, plain=True)


class ModelCards:
    """The open lists of one hub, in memory: after a restart the owner asks again."""

    def __init__(self) -> None:
        self._open: dict[str, ModelCard] = {}

    def show(self, card: ModelCard) -> None:
        where = (card.chat, card.thread, card.sender)
        now = time.monotonic()
        for token, other in tuple(self._open.items()):
            if (other.chat, other.thread, other.sender) == where or now - other.made > LASTS_S:
                del self._open[token]
        while len(self._open) >= MAX_CARDS:
            del self._open[next(iter(self._open))]
        self._open[card.token] = card

    def get(self, token: str) -> ModelCard | None:
        card = self._open.get(token)
        if card is not None and time.monotonic() - card.made > LASTS_S:
            self.drop(card)
            return None
        return card

    def drop(self, card: ModelCard) -> bool:
        """Whether *card* was still open."""
        return self._open.pop(card.token, None) is not None


# ── what is offered ─────────────────────────────────────────────────


def _local_words(about: dict) -> str:
    words = [str(about[key]) for key in ("parameters", "quantization") if about.get(key)]
    if type(tokens := about.get("context_tokens") or about.get("max_context_tokens")) is int:
        words.append(f"reads {tokens:,} tokens")
    return ", ".join(words)


def _cloud_words(about: dict | None) -> str:
    if not about or about.get("input_usd") is None:
        return "no known price"
    return f"${about['input_usd']:g} in, ${about['output_usd']:g} out per million tokens"


async def offer(ctx: Any) -> str:
    """The words ``/model`` adds under its report when this reply can carry buttons, else ""."""
    from .. import runtime_commands
    from .. import session_runtime as runtime
    from ..commands import offer_card, takes_buttons

    who = ctx.principal
    session = str(getattr(ctx.orch, "session_id", None) or "")
    if not takes_buttons() or who.channel != "telegram" or not (who.sender and who.chat and session):
        return ""
    try:
        listing = await runtime_commands.message_models(ctx.orch)
    except Exception:  # noqa: BLE001 — the report above it is still an answer
        logger.warning("the models to choose from could not be listed", exc_info=True)
        return "The models could not be listed now. Name one with /model <provider>:<model>, or try again."
    choices, refused = [], []
    for row in listing["local"]:
        choices.append(Choice(row["provider"], row["model"], runtime.PROVIDER_LABELS[row["provider"]],
                              _local_words(row["about"])))
    for provider in listing["cloud"]:
        if provider["problem"]:
            refused.append(f"{provider['name']} cannot be chosen now: {provider['problem']}.")
            continue
        choices += [Choice(provider["provider"], row["model"], provider["name"], _cloud_words(row["about"]))
                    for row in provider["models"]]
    for row in listing["committees"]:
        if row["problem"]:
            refused.append(f"The preset {row['model']} cannot be chosen now: {row['problem']}.")
        else:
            choices.append(Choice(row["provider"], row["model"], "Several models together",
                                  f"asks {len(row['members'])} models, "
                                  + ("all on this hub's own servers" if row["local"] else "some in the cloud")))
    usable = [choice for choice in choices if runtime._MODEL_RE.fullmatch(choice.model)]
    if left := len(choices) - len(usable[:MAX_CHOICES]):
        refused.append(f"{left} more cannot be shown here; name one with /model <provider>:<model>.")
    if len(refused) > 4:
        refused = [*refused[:4], f"{len(refused) - 4} more cannot be chosen now."]
    if not usable:
        return "\n".join(["There is no model to choose here now: no local model server answers with one.", *refused])
    with runtime_commands._peek(ctx):
        chosen = runtime.choice_for(getattr(ctx.orch, "llm_router", None), "jarvis")
        now, current = ((f"{chosen.label}, {runtime.SOURCES[chosen.model_source]}", chosen.label) if chosen
                        else ("Nerva's own routing", ""))
    card = ModelCard(tuple(usable[:MAX_CHOICES]), session, str(who.sender), str(who.chat), who.thread,
                     now=now, current=current, refused=tuple(refused))
    offer_card(card)
    return card.first()[0]


# ── a tap ───────────────────────────────────────────────────────────


async def tapped(orch: Any, callback: dict, principal: Any) -> Tap:
    """Apply one tap for the *principal* who made it and bring the message up to date."""
    match = _DATA.fullmatch(callback.get("data") or "")
    message = callback["message"]
    if match is None or principal.admin is not True:
        return Tap()
    token, action, number = match.groups()
    card = orch.model_cards.get(token)
    if card is None:
        # The owner's own old list: say why nothing happens and take its buttons away.
        return await _show(orch, message, Tap(notice=f"This list is closed. {AGAIN}", markup=_NO_BUTTONS))
    if not card.sent.is_set():              # a tap can overtake the receipt of its own message
        try:
            await asyncio.wait_for(card.sent.wait(), _SENT_WAIT_S)
        except TimeoutError:
            return Tap()
    thread = message.get("message_thread_id")
    if (card.message_id is None or message.get("message_id") != card.message_id
            or str(message["chat"]["id"]) != card.chat or principal.sender != card.sender
            or (None if thread is None else str(thread)) != card.thread):
        return Tap()
    if card.busy:
        return Tap(notice="Nerva is still working on your last tap.")
    card.busy = True
    try:
        return await _show(orch, message, await _apply(orch, card, action, int(number or 0), principal))
    finally:
        card.busy = False


async def _apply(orch: Any, card: ModelCard, action: str, number: int, principal: Any) -> Tap:
    from ..commands import CommandContext

    if action == "x":
        orch.model_cards.drop(card)
        return Tap(True, "closed", "Closed. Nothing changed.", "The model list is closed. Nothing changed.",
                   _NO_BUTTONS, settled=True)
    if orch._channel_session_now(card.source, shares_conversation(orch.get_setting, card.source)) != card.session:
        orch.model_cards.drop(card)
        return Tap(False, "moved", f"This chat is on another conversation now. {AGAIN}",
                   f"This chat has moved on to another conversation, so nothing changed. {AGAIN}",
                   _NO_BUTTONS, settled=True)
    if action in "fgp":
        card.asking = None
        if action == "g" and number < len(card.groups):
            card.group = card.groups[number]
        elif action == "f":
            card.group = None
        text, markup = (card.providers() if card.folded and card.group is None
                        else card.page(number if action == "p" else 0))
        return Tap(True, "updated", "", text, markup)
    ctx = CommandContext(orch=orch, principal=dataclasses.replace(principal, thread=card.thread), name="model", args="")
    with orch.on_session(card.session):
        if action == "d":
            return await _settle(orch, card, ctx, None)
        if action in "cy" and number < len(card.choices):
            return await _choose(orch, card, ctx, number, confirmed=action == "y")
    return Tap()


async def _choose(orch: Any, card: ModelCard, ctx: Any, number: int, *, confirmed: bool) -> Tap:
    from .. import runtime_commands
    from .. import session_runtime as runtime
    from ..llm import selection_guards

    choice = card.choices[number]
    try:
        if runtime.default_store().unreadable:
            raise runtime.RuntimeChoiceError(runtime.UNREADABLE)
        chosen = await runtime_commands.choose_model(orch, choice.model, "session", named=choice.provider)
        if await asyncio.to_thread(runtime.stays_local, **chosen):
            return await _settle(orch, card, ctx, chosen)
        models = await asyncio.to_thread(runtime_commands.cloud_models, orch, chosen)
        findings = await asyncio.to_thread(selection_guards.evaluate, [
            selection_guards.Choice("chat model", provider, model) for provider, model in models])
        told = (f"{chosen['provider']}:{chosen['model']}", await runtime_commands.leaves_words(chosen, models),
                *(found.message for found in findings))
        if not confirmed or card.asking != number or card.asked != told:
            # Also when what was confirmed is no longer what would happen: a price or a policy changed.
            card.asking, card.asked = number, told
            text, markup = card.question(number, f"Use {told[0]} in this conversation?\n" + "\n".join(told[1:]))
            return Tap(True, "asked", "Please confirm.", text, markup)
        await asyncio.to_thread(selection_guards.record, findings, "Telegram", getattr(orch, "audit", None))
        return await _settle(orch, card, ctx, chosen)
    except (runtime.RuntimeChoiceError, selection_guards.ConsentNotRecorded) as exc:
        card.asking = None
        text, markup = card.providers() if card.folded and card.group is None else card.page(_page_of(card, number))
        return Tap(False, "refused", "Nothing changed.", f"{exc}\n\n{text}", markup)


def _page_of(card: ModelCard, number: int) -> int:
    before = sum(card.group is None or choice.group == card.group for choice in card.choices[:number])
    return before // PAGE


async def _settle(orch: Any, card: ModelCard, ctx: Any, chosen: dict[str, str] | None) -> Tap:
    """Save the choice (None: Nerva's own routing again) and end the list."""
    from .. import runtime_commands
    from .. import session_runtime as runtime

    if not orch.model_cards.drop(card):         # a newer list replaced this one while it was checked
        return Tap(notice=f"This list is closed. {AGAIN}")
    try:
        words = (await runtime_commands.use_model(ctx, chosen, "session") if chosen is not None
                 else runtime_commands.back_to_routing(ctx))
    except runtime.RuntimeChoiceError as exc:
        return Tap(False, "refused", "Nothing changed.", str(exc), _NO_BUTTONS, settled=True)
    except OSError:
        logger.warning("the model tapped in a chat could not be saved", exc_info=True)
        return Tap(False, "refused", "Nothing changed.", runtime_commands._NOT_SAVED, _NO_BUTTONS, settled=True)
    label = f"{chosen['provider']}:{chosen['model']} answers here now." if chosen else "Nerva chooses here again."
    return Tap(True, "chosen", label, words, _NO_BUTTONS, settled=True)


async def _show(orch: Any, message: dict, tap: Tap) -> Tap:
    """Bring the list's message up to date. What a tap changed is said even when Telegram does not
    take the edit; a page that could not be turned can be tapped again."""
    adapter = (getattr(orch, "channels", None) or {}).get("telegram")
    chat, topic = message["chat"]["id"], message.get("message_thread_id")
    edit = getattr(adapter, "edit_pending_card", None)
    shown = callable(edit) and await edit(chat, message["message_id"], tap.text, tap.markup or _NO_BUTTONS)
    if not shown and tap.settled:
        place = {"message_thread_id": topic} if topic is not None else {}
        await orch.channel_manager.send("telegram", tap.text, chat_id=chat, **place, voice=False, plain=True)
    notice = tap.notice
    if not shown and tap.status == "updated":
        notice = "The list could not be updated. Tap again."
    return dataclasses.replace(tap, shown=True, notice=notice)
