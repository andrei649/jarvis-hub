"""
telegram.py — Telegram channel adapter.

Long-polls Telegram for incoming messages and forwards
responses back as Telegram replies.
Uses the PermissionGate to enforce domain restrictions.
"""

import asyncio
import contextlib
import contextvars
import dataclasses
import functools
import hashlib
import json
import logging
import math
import re
import time
import uuid
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Callable, NamedTuple, Optional

import httpx

from . import audio_container, delivery_ledger, media_delivery, redelivery, transport, turn_answers, turn_key
from .credentials import credential_is_configured
from .connect_deadline import DEFAULT_CONNECT_TIMEOUT, channel_connect_timeout
from .backfill import (
    COMMAND_REFUSED,
    LATE_COMMAND_REFUSED,
    TAP_REFUSED,
    BackfillBudget,
    delivered_late,
    is_backlog,
    looks_like_command,
    plausible_date,
    stale_order,
)
from . import base
from .base import LANE_DRAIN_BUDGET, ChannelAdapter
from .catalog import SHIPPED
from .chat_lanes import ChatLanes
from .reconnect import FATAL_REPROBE_S, Backoff, PollingCircuit, classify_status
from .ephemeral import EphemeralDeletes, EphemeralReply, ephemeral_ttl
from .group_policy import ANSWER, DROP, OBSERVE, GateDecision, GroupPolicy
from . import inbound_place, inbound_policy, inline_picker, reactions
from .line import Line, over_tls
from .model_picker import PREFIX as PICKER_PREFIX
from .inbound_media import (
    KIND_ANIMATION,
    KIND_AUDIO,
    KIND_DOCUMENT,
    KIND_LOCATION,
    KIND_PHOTO,
    KIND_STICKER,
    KIND_VIDEO,
    KIND_VIDEO_NOTE,
    KIND_VOICE,
    classify,
    describe,
    turn_text,
)
from .inbound_video import REASON_TOO_LARGE as VIDEO_REASON_TOO_LARGE
from .inbound_video import (
    InboundVideoReader,
    VideoUnderstanding,
)
from .inbound_video import note as video_note
from .inbound_video import turn_text as video_turn_text
from .inbound_document import InboundDocumentReader
from .inbound_document import DocumentText as InboundDocumentText
from .inbound_document import REASON_DOWNLOAD as DOCUMENT_REASON_DOWNLOAD
from .inbound_document import REASON_TOO_LARGE as DOCUMENT_REASON_TOO_LARGE
from .inbound_document import note as document_note
from .inbound_document import told as document_told
from .inbound_document import turn_text as document_turn_text
from . import turn_sign, unbegun, voice_mode
from .batching import Coalescer, configured, is_command
from .inbound_voice import (
    AUDIO_CUT_LINE,
    CUT_LINE,
    InboundVoiceReader,
    Transcript,
    audio_turn_text,
    echo_line,
)
from .inbound_voice import REASON_DOWNLOAD as VOICE_REASON_DOWNLOAD
from .inbound_voice import REASON_TOO_LARGE as VOICE_REASON_TOO_LARGE
from .inbound_voice import note as voice_note
from .inbound_voice import turn_text as voice_turn_text
from .pairing import BLOCKED, HeldReply, unknown_dm_ignored
from .media_limits import MediaTooLarge, too_large_note
from .media_reader import (
    REASON_DOWNLOAD,
    REASON_TOO_LARGE,
    Description,
    InboundImageReader,
)
from .media_reader import note as read_note
from .media_reader import turn_text as image_turn_text
from .sticker_reader import StickerCaptioner
from .sticker_reader import note as sticker_note
from .sticker_reader import turn_text as sticker_turn_text
from .outbound_safety import may_become_silence, safe_stream_prefix, sanitize_outbound
from .render import chunk, to_plain, to_telegram_html
from .send_result import SendResult, result_of
from .spoken_reply import REASON_PARTIAL, REASON_SEND, Reading, SpokenReply
from ..approval_commands import names_requests
from ..commands import MESSAGE_ARRIVED
from ..command_source import plaintext_restart, restart_command_text
from ..log_safe import log_safe
from ..settings_db import get_value
from ..turn_notices import FootedReply, spoken_text
from ..owner_once_context import OwnerReplySource, bind_owner_reply_source, close_owner_reply_source

logger = logging.getLogger("jarvis.channels.telegram")

TELEGRAM_MAX_MESSAGE_LENGTH = SHIPPED["telegram"].max_message_length
#: G16: the longest one attachment's checks may take before it is refused.
MEDIA_RESOLVE_TIMEOUT_S = 10.0
#: What the Action Kernel is asked about a file as: an attachment of a reply, or the file of a
#: script's own message (H480).
FILE_KINDS = ("channel.reply", "channel_send")
#: The file name ending of a scheduled artifact, whose stored name is only its id.
ARTIFACT_SUFFIX = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp",
                   "application/pdf": ".pdf", "audio/wav": ".wav", "audio/ogg": ".ogg", "audio/mpeg": ".mp3",
                   "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm"}
#: The file suffix a spoken reply is posted with, by its audio type ("bin" for any other).
VOICE_SUFFIX = {"audio/mpeg": "mp3", "audio/ogg": "ogg", "audio/wav": "wav", "audio/mp4": "m4a",
                "audio/flac": "flac"}
#: Seconds between two edits of a streaming draft — Telegram's per-message edit budget is
#: about one a second; going faster earns a 429 and a frozen message.
STREAM_EDIT_INTERVAL = 1.2
#: H528: said where a voice note holds less than the message above it.
REST_IN_TEXT = "The rest of the answer is in the text above."
#: Telegram takes the sign "recording a voice message" down after five seconds.
RECORDING_SIGN_S = 4.5
#: H683: how long a stopped turn waits for Telegram's answer to the piece it was just showing.
STOP_SETTLE_S = 1.0
#: The rest after a 429 that does not say how long.
SIGNS_REST_S = 5.0
_STREAM_CURSOR = " ▍"
#: H105: the sign for each state of a turn. Telegram takes only the reactions of its own list, which
#: has no check mark and no cross.
TURN_SIGNS = {turn_sign.WORKING: "👀", turn_sign.DONE: "👍", turn_sign.SILENT: "👍",
              turn_sign.WAITING: "🙏", turn_sign.NOT_DONE: "👎"}


class _TurnScope:
    """One turn of one chat while it runs (see :data:`_RUNNING_TURN`)."""

    __slots__ = ("channel", "chat_id", "running", "message_thread_id", "turn_id", "message_id", "reply_to", "asker")

    def __init__(self, channel, chat_id, message_thread_id=None, message_id=None, reply_to=None) -> None:
        #: H683: the message that message was a reply to.
        self.reply_to = reply_to
        #: Who wrote the message the turn answers; "" when nobody did.
        self.asker = ""
        self.channel, self.chat_id, self.running = channel, chat_id, True
        #: H105: the message the turn answers (the last one of a burst), when it is known.
        self.message_id = message_id
        self.message_thread_id = message_thread_id
        #: G16: keys this turn's attachments, so a retry within the turn sends a file once
        #: and the owner asking for it again in a later turn gets it again.
        self.turn_id = uuid.uuid4().hex

    def answers(self, channel, chat_id) -> bool:
        """Is a reply to *chat_id* on *channel*, sent in this scope, this turn's own reply?"""
        return self.running and self.channel is channel and self.chat_id == chat_id


#: H071 x H117: the turn whose context this code runs in. ``_run_turn`` sets it for the length
#: of one turn, and whatever the turn schedules copies it: a task it creates (asyncio copies the
#: context into a new task), a thread it starts with ``asyncio.to_thread``, a loop callback it
#: schedules (``call_soon``, ``call_soon_threadsafe``, ``call_later``), and in turn whatever
#: those schedule. ``_after_reply`` lets a reply take the chat's voice mark only inside the scope
#: of that chat's turn, and only while the turn still runs. So a send from outside it (the daily
#: digest, an outbound notice, another chat's turn) is never the answer to a voice note, and once
#: the turn ends its scope is closed and answers nothing: a task, callback or job it left behind
#: never takes a later turn's mark. While the turn runs, though, the scope is that wide. After a
#: turn adds a job to APScheduler's ``AsyncIOScheduler`` (its wakeup runs through
#: ``call_soon_threadsafe`` and re-arms itself with ``call_later``), the jobs the scheduler fires
#: run in that turn's context until it is next woken from elsewhere; one that fires before the
#: turn ends and sends to the turn's chat (the daily digest, in the owner chat) can take the
#: turn's mark as if it were the answer. (``loop.run_in_executor`` copies no context, so a reply
#: marshalled back from such a thread is never the answer either.)
_RUNNING_TURN: contextvars.ContextVar = contextvars.ContextVar("telegram_running_turn", default=None)
_TOPIC_REPLY: contextvars.ContextVar = contextvars.ContextVar("telegram_reply_topic", default=None)


@dataclass
class WireCall:
    """One Bot API request as it went out, and what Telegram answered. No text and no path: a
    delivery check (:mod:`.live_trial`) counts and compares, it does not read. Only for a message
    the check wrote itself is the answer kept (``wire_log(answers=True)``)."""

    method: str
    chat: str
    #: The digest of the file it carried, None for words.
    sha256: str | None = None
    #: The HTTP status; None while there is no answer, and for good when none came.
    status: int | None = None
    #: The message Telegram confirmed (0: none), and the chat its answer names.
    message_id: int = 0
    answered_chat: str | None = None
    #: The answer came over TLS (the client verifies that its other end is the Bot API host).
    over_tls: bool = False
    #: No connection was made, so nothing of it can have arrived (the resend rule tries it again).
    never_left: bool = False
    #: The topic it was addressed to, and the one Telegram's answer names.
    topic: int | None = None
    answered_topic: int | None = None
    #: The message as Telegram stored it, when the check asked to keep it.
    stored: dict | None = field(default=None, repr=False)

    def answered(self, resp, *, keep: bool = False) -> None:
        self.status, self.message_id = resp.status_code, _message_id_of(resp)
        self.over_tls = over_tls(resp)
        if self.message_id:
            message = resp.json()["result"]
            chat = message.get("chat")
            self.answered_chat = str(chat["id"]) if isinstance(chat, dict) and "id" in chat else None
            self.answered_topic = message.get("message_thread_id")
            self.stored = message if keep else None


class WireLog(list):
    """The requests of one context, in order; *answers* keeps the messages Telegram stored too."""

    def __init__(self, *, answers: bool = False) -> None:
        super().__init__()
        self.answers = answers


#: The list the requests made in this context are written down in, while somebody looks.
_WIRE: contextvars.ContextVar[WireLog | None] = contextvars.ContextVar("telegram_wire", default=None)


@contextlib.contextmanager
def wire_log(*, answers: bool = False):
    """Every message, file and edit this context sends to Telegram, in order."""
    calls = WireLog(answers=answers)
    token = _WIRE.set(calls)
    try:
        yield calls
    finally:
        _WIRE.reset(token)


class _Page(NamedTuple):
    """When one getUpdates page came back, read once as it did (see ``_reason_arrival``):
    ``now`` on ``decision_reason_clock`` (None when no clock is wired or the reading failed),
    ``wall`` on the host's wall clock (None when unreadable), and ``previous``, the ``now`` of
    the page before it (None before the first page, or after a page whose reading failed). A
    page whose handling raised before every update in it was handled does not count: the
    updates after the failing one come again, and the page before it stays their bound.
    ``native_at`` is a separate monotonic getUpdates-return stamp for native consent:
    configurable reason clocks and Telegram's coarse date never extend its deadline."""

    previous: Optional[float]
    now: Optional[float]
    wall: Optional[float]
    native_at: Optional[float] = None


def _is_instant(value) -> bool:
    """A finite int or float. A bool is not an instant, and nor is an int too large for a
    float: False, never an OverflowError, whatever a clock or Telegram's ``date`` holds."""
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


class TelegramDraft:
    """One reply written in place as the model produces it (Hermes absorption 4c).

    On a chat surface a long silence and a crash look the same. The first token sends the
    message; later tokens edit it, at most one edit per :data:`STREAM_EDIT_INTERVAL` and
    only when the visible text changed; ``finish()`` renders the final text exactly as
    ``send()`` would — the first chunk lands in the edited message, further chunks follow
    as new messages. Every step is best effort and never raises into the turn. A definite
    failed edit may fall back to a fresh send; an uncertain send or edit permanently
    stops this draft's transport so it cannot duplicate a message Telegram may have
    stored. ``finish()`` is True only when the final text was confirmed delivered.
    The turn's status lines (H430: the recall indicator, from the moment each
    memory prefetch lands, ``show_footer``) sit under the text while it is written; the
    final text brings its own (a ``FootedReply``), and a voice note speaks the reply alone.

    H068: when the text pauses while the turn goes on, ``refresh`` shows a status line under it
    until more text comes; no two frames are ever under way at once, so a late one cannot
    overwrite the final text.

    H081: the reply has one receipt from its first frame to its final text. A frame that surely
    never left takes it back, so the whole reply sent instead has the same key. The text is kept
    for a restart once it is final. *receipted*: the caller holds that receipt (an approved reply).
    """

    def __init__(self, channel: "TelegramChannel", chat_id, *, interval: float | None = None,
                 clock: Callable[[], float] = time.monotonic, topic: int | None = None,
                 receipted: bool = False) -> None:
        self._channel = channel
        self._chat_id = chat_id
        self._topic = topic
        self._receipted = receipted
        self._status = ""
        self._frame = asyncio.Lock()
        self._interval = STREAM_EDIT_INTERVAL if interval is None else float(interval)
        self._clock = clock
        self._text = ""
        self._message_id: Optional[int] = None
        self._uncertain = False
        self._last_edit = 0.0
        self._last_shown = ""
        self._cap = channel.descriptor.max_message_length or TELEGRAM_MAX_MESSAGE_LENGTH
        self._footer: tuple[str, ...] = ()
        self._receipt: Optional[delivery_ledger.Delivery] = None
        self._refused = False
        self._cut = False
        self.finished = False

    @property
    def started(self) -> bool:
        # An unconfirmed first send may already be visible to the recipient.
        # Tell the orchestrator it started so it cannot resend the whole reply.
        return self._message_id is not None or self._uncertain or self._refused

    def _open_receipt(self) -> bool:
        """The row of this reply. False when it must not be sent: this very message was already
        answered, or its chat is gone. A ledger that cannot be written stops nothing."""
        if self._receipt is not None or self._receipted:
            return True
        try:
            store = delivery_ledger.store()
            if store is None:
                return True
            with turn_key.replying():
                key = turn_key.next_key(self._channel.channel_id, self._chat_id)
            receipt = store.open_delivery(self._channel.channel_id, self._chat_id, "", key=key, auto=True)
        except Exception:
            logger.warning("Delivery ledger unavailable for a reply written in place", exc_info=True)
            return True
        if not receipt.send:
            self._refused = True
            return False
        receipt.attempting()
        self._receipt = receipt
        return True

    def _take_back_receipt(self) -> None:
        receipt, self._receipt = self._receipt, None
        if receipt is None:
            return
        turn = turn_key.of_chat(self._channel.channel_id, self._chat_id)
        if turn is not None:
            turn.give_back(turn_key.REPLY)
        try:
            receipt.store.withdraw(receipt.id)
        except Exception:
            logger.warning("Delivery ledger write failed (withdraw)", exc_info=True)

    def _keep(self, final_text) -> None:
        chat = {"chat_id": self._chat_id}
        copy = redelivery.kept(self._channel.channel_id, str(self._chat_id), final_text, chat)
        if copy is None:
            return
        try:
            self._receipt.store.keep_reply(self._receipt.id, copy, len(str(final_text)))
        except Exception:
            logger.warning("a reply's text could not be kept for a restart", exc_info=True)

    def abandon(self) -> None:
        """The turn ended without a final text (it was cancelled): close the receipt."""
        if not self.finished and self._receipt is not None:
            self._receipt.unfinished()
            self._receipt.arrived([self._message_id] if self._message_id is not None else [])
        self.finished = True
        self._channel.writes(self._chat_id, self._message_id, False)

    @property
    def text(self) -> str:
        return self._text

    @property
    def interval(self) -> float:
        return self._interval

    def _place(self):
        """The topic a reply outside any turn goes to; a turn's own scope names its topic."""
        return contextlib.nullcontext() if self._topic is None else self._channel._in_topic(self._chat_id, self._topic)

    async def push(self, token) -> None:
        """Append *token*; show progress when allowed. Cancellation propagates."""
        if self.finished:
            return
        self._text += str(token or "")
        self._status = ""
        if self._uncertain or self._refused or self._frame.locked():
            return
        if not self._text.strip():
            return
        if self._message_id is None and may_become_silence(self._text):
            # H069: a reply that may still be the agent's "[SILENT]" is not started.
            return
        if self._message_id is None and not safe_stream_prefix(media_delivery.strip_partial(self._text)):
            # Review M2: nothing whole to show yet (an unfinished word may be a secret).
            return
        async with self._frame:
            with self._place():
                await self._show_frame()

    async def refresh(self, status: str) -> bool:
        """Show *status* under the text that is already in the chat. Whether it is there now. It
        is a sign and nothing else: one that failed or was not confirmed leaves the draft as it was."""
        if self.finished or self._message_id is None or self._uncertain or self._frame.locked():
            return False
        async with self._frame:
            self._status = status
            shown = self._preview()
            if shown == self._last_shown:
                return True
            edited = await self._channel._edit_message(
                self._chat_id, self._message_id, shown, plain=to_plain(self._preview_source()))
            self._last_edit = self._clock()
            if edited:
                self._last_shown = shown
            return bool(edited)

    async def _answered(self, call):
        """What Telegram says to *call*. A turn that is stopped meanwhile waits a moment for it, so
        that the message it leaves can say so; ``_show_frame`` then passes the stop on."""
        task = asyncio.ensure_future(call)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                try:
                    await asyncio.wait({task}, timeout=STOP_SETTLE_S)
                finally:
                    if not task.done():
                        task.cancel()
            if not task.done() or task.cancelled():
                raise
            self._cut = True
            return task.result()

    async def _show_frame(self) -> None:
        await self._draw_frame()
        if self._cut:
            self._cut = False
            raise asyncio.CancelledError

    async def _draw_frame(self) -> None:
        try:
            now = self._clock()
            if self._message_id is None:
                if not self._open_receipt():
                    return
                self._message_id = await self._answered(self._channel._send_message(
                    self._chat_id, self._preview(), plain=to_plain(self._preview_source()),
                ))
                if type(self._message_id) is not int or self._message_id <= 0:
                    self._message_id = None
                    self._uncertain = True
                    return
                self._channel.writes(self._chat_id, self._message_id, True)
                self._last_edit = now
                self._last_shown = self._preview()
                return
            if now - self._last_edit < self._interval:
                return
            shown = self._preview()
            if shown == self._last_shown:
                return
            edited = await self._answered(self._channel._edit_message(
                self._chat_id, self._message_id, shown, plain=to_plain(self._preview_source()),
            ))
            if edited is None:
                # An approved text is known whole, so its final edit may go over this one: that
                # repeats nothing, and leaving it out would leave half of what was approved.
                self._uncertain = not self._receipted
                return
            if edited:
                self._last_shown = shown
            self._last_edit = now
        except asyncio.CancelledError:
            # The request may have reached Telegram before the caller cancelled.
            # Propagate cancellation while fencing every later draft transport.
            self._uncertain = True
            raise
        except Exception as exc:
            delivery_ledger.note_send_failure(exc=exc)
            if delivery_ledger.classify_send_failure(exc=exc).ambiguous:
                self._uncertain = True
            elif self._message_id is None:
                self._take_back_receipt()
            logger.debug("Telegram draft frame skipped: %s", type(exc).__name__)

    def show_footer(self, lines) -> None:
        """Show *lines* under the text from the next frame on. One assignment, so it is
        safe from the thread a prefetch ran on; it never starts the message by itself (a
        turn that ends silent leaves nothing behind)."""
        self._footer = tuple(str(line) for line in lines or () if str(line).strip())

    def _preview_source(self) -> str:
        lines = [line for line in (self._status, *self._footer) if line]
        footer = ("\n\n" + "\n".join(lines)) if lines else ""
        budget = self._cap - len(_STREAM_CURSOR) - 1 - len(footer)
        # G16: a `MEDIA: /path` line is never streamed; finish() attaches the file.
        # Review M2: whole words only, and the tail a held credential could hide in.
        source = safe_stream_prefix(media_delivery.strip_partial(self._text))
        if len(source) > budget:
            source = source[:budget] + "…"
        return source + _STREAM_CURSOR + footer

    def _preview(self) -> str:
        return to_telegram_html(self._preview_source())

    async def finish(self, final_text: Optional[str] = None) -> SendResult:
        """Deliver the final text: edit the streamed message, then send any overflow."""
        if self.finished:
            return SendResult.refused("already_finished")
        self.finished = True
        if self._refused:
            return SendResult.refused("already_tried")
        sent = SendResult.unconfirmed("no_answer")
        files = None                                # cancelled before the frame below has landed
        receipt = self._receipt
        if receipt is not None:
            self._keep(self._text if final_text is None else final_text)
        # Without a receipt of its own, what is sent below writes one.
        outcome, watch = delivery_ledger.begin_outcome() if receipt is not None else (None, None)
        try:
            async with self._frame:                 # a frame still under way lands first
                with turn_answers.claimed() as files, self._place():
                    if not self._uncertain:
                        sent = await self._finish_delivery(final_text)
            if receipt is not None:
                outcome.ambiguous = outcome.ambiguous or self._uncertain
                sent = result_of(sent, outcome)
                receipt.finished(bool(sent), outcome)
                receipt.arrived([self._message_id] if self._message_id is not None else [])
                delivery_ledger.note_target(receipt.store, self._channel.channel_id, str(self._chat_id),
                                            bool(sent), outcome)
            return sent
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                self._uncertain = True
            if receipt is not None:
                receipt.raised(exc)
            raise
        finally:
            self._channel.writes(self._chat_id, self._message_id, False)
            if watch is not None:
                delivery_ledger.end_outcome(watch)
            # A draft bypasses the manager; once started, a part of it is in the chat either way.
            if (sent or self.started or files) and not self._receipted:
                turn_answers.note(self._channel.channel_id, self._chat_id,
                                  self._text if final_text is None else final_text,
                                  confirmed=bool(sent or files), files=files)

    async def _finish_delivery(self, final_text: Optional[str]) -> SendResult:
        """The final delivery; the wrapper owns cancellation fencing."""
        with delivery_ledger.outcome_scope() as outcome:
            return result_of(await self._deliver_final(final_text), outcome)

    async def _deliver_final(self, final_text: Optional[str]) -> bool | SendResult | None:
        text = self._text if final_text is None else str(final_text or "")
        if not text.strip():
            return SendResult.refused("nothing_to_say")
        # G16 (H070): MEDIA: lines in a streamed reply are attached after the final edit.
        cleaned, media = self._channel._take_media(
            self._chat_id, final_text if final_text is not None else text, plain=False)
        if media:
            if self._message_id is None:
                if not str(cleaned or "").strip():
                    return await self._channel._deliver_media(self._chat_id, media)
                ok = await self._channel.send(cleaned, chat_id=self._chat_id)
                if ok:
                    await self._channel._deliver_media(self._chat_id, media)
                return ok
            final_text, text = cleaned, str(cleaned or "") or "\u2026"
        if self._message_id is None:
            # A FootedReply goes to send() whole, so its footer stays out of the voice note.
            return await self._channel.send(
                final_text if isinstance(final_text, FootedReply) else text, chat_id=self._chat_id)
        pieces = chunk(text, self._cap)

        async def last_edit() -> bool | None:
            done = await self._channel.edit_message(self._chat_id, self._message_id, pieces[0])
            if done is None:
                delivery_ledger.note_unconfirmed_ack()
            return done

        edit = await self._channel.with_retry(last_edit)
        ok = bool(edit)
        if edit.kind == "unconfirmed":
            self._uncertain = True
            return False
        if ok:
            delivery_ledger.note_message_id(self._message_id)
        else:
            ok = await self._channel._send_chunk(self._chat_id, pieces[0])
            if not ok:
                delivery_ledger.note_partial()       # what was shown so far is in the chat
                return False
        for piece in pieces[1:]:
            if not await self._channel._send_chunk(self._chat_id, piece):
                delivery_ledger.note_partial()
                return False
        if ok:
            # Same rule as `send()`: the text landed, so the chat's voice mode applies, to
            # the reply alone (the footer's status lines are for reading).
            await self._channel._after_reply(
                self._chat_id, text if final_text is None else spoken_text(final_text))
        if media:
            await self._channel._deliver_media(self._chat_id, media)
        return ok


def _message_id_of(resp) -> int:
    """A confirmed Bot API message id; zero means the send is unconfirmed."""
    status = getattr(resp, "status_code", None)
    if (type(status) is not int or not 200 <= status < 300
            or getattr(resp, "is_success", True) is False):
        return 0
    try:
        payload = resp.json()
    except Exception:
        return 0
    result = payload.get("result") if type(payload) is dict and payload.get("ok") is True else None
    value = result.get("message_id") if type(result) is dict else None
    return value if type(value) is int and value > 0 else 0


TELEGRAM_API_HOST = "api.telegram.org"


def _link_refusal_silent(pairing, uid) -> bool:
    """H059 — whether a link that pairs nobody is refused without a word in a direct chat: to
    a blocked sender, and to an unpaired one while the owner ignores unknown senders."""
    try:
        if pairing.status("telegram", str(uid)) == BLOCKED:
            return True
        if pairing.is_allowed("telegram", str(uid)) is True:
            return False
    except Exception:
        logger.warning("Pairing store unreadable while refusing a link", exc_info=True)
    return unknown_dm_ignored()


class TelegramHostRefused(RuntimeError):
    """The Bot API client was asked to dial a host other than the Telegram Bot API."""


#: Every reader's own name for "over the limit": the sender is told the limit itself.
_TOO_LARGE = frozenset({REASON_TOO_LARGE, VIDEO_REASON_TOO_LARGE, DOCUMENT_REASON_TOO_LARGE, VOICE_REASON_TOO_LARGE})


def _unread(result, note: Callable) -> str:
    """The clause that says why one attachment was not read."""
    return too_large_note() if result.reason in _TOO_LARGE else note(result)


async def _bot_api_only(request: httpx.Request) -> None:
    """Request hook (H381): the channel's client is reachable as ``channel.client``, so it
    refuses, before transport entry, every request that is not HTTPS to the Bot API host;
    it cannot be used to carry anything elsewhere."""
    if request.url.scheme != "https" or request.url.host != TELEGRAM_API_HOST:
        raise TelegramHostRefused("telegram_host_refused")
    # H254: a token its external source has ended is stopped here, whoever still holds it.
    from agents.core.security.secret_sources.leases import refuse_withdrawn

    refuse_withdrawn(request.url, request.headers.items())


#: H100 — pause after an error while handling a page (not a transport failure).
HANDLING_ERROR_PAUSE = 1.0
#: H100 — how long a poll may stay open past the wait it asked Telegram for, the connection apart.
POLL_GRACE_S = 45.0
#: H682 — how long Telegram may show one person the same answer again. Short: a person taken off
#: the list must not go on seeing it.
INLINE_CACHE_S = 5
#: H100 — how long after a failed getMe the poll loop asks again.
IDENTITY_AGAIN_S = 30.0
#: H100 — how the poll loop waits out a rung of the reconnect ladder (a test seam).
_backoff_sleep = asyncio.sleep
_MESSAGE_KEYS = ("message", "edited_message", "channel_post", "edited_channel_post")
#: H080: every kind of update that is read here. Telegram leaves reactions out unless they are named, and
#: a list that is sent replaces its own, so the others are named too.
_UPDATE_KINDS = (*_MESSAGE_KEYS, "callback_query", "inline_query", "message_reaction")


def _update_message(up) -> Optional[dict]:
    if not isinstance(up, dict):
        return None
    for key in _MESSAGE_KEYS:
        value = up.get(key)
        if isinstance(value, dict):
            return value
    return None


def topic_id(msg) -> Optional[int]:
    """H113 — the forum topic *msg* was written in, or None. Telegram also puts a
    ``message_thread_id`` on an ordinary reply in a group without topics; only
    ``is_topic_message`` says that the number names a topic, one a message can be sent to."""
    if not isinstance(msg, dict) or msg.get("is_topic_message") is not True:
        return None
    topic = msg.get("message_thread_id")
    return topic if type(topic) is int and topic > 0 else None


def _written_at(msg) -> Optional[float]:
    """When *msg* was written or last changed, by Telegram's clock; None when it does not say."""
    for stamp in ("edit_date", "date"):
        at = msg.get(stamp)
        if type(at) is int and 0 < at < 1 << 40:
            return float(at)
    return None


def _topic_is_gone(resp) -> bool:
    """Whether a 400 says that the topic no longer exists: no other wording of the message helps."""
    try:
        said = resp.json().get("description")
    except Exception:
        return False
    return delivery_ledger.classify_send_failure(status=resp.status_code, description=said).kind == "thread_not_found"


def _in_real_topic(msg):
    """*msg* without the ``message_thread_id`` of a mere reply chain."""
    if isinstance(msg, dict) and "message_thread_id" in msg and topic_id(msg) is None:
        return {key: value for key, value in msg.items() if key != "message_thread_id"}
    return msg


class TelegramChannel(ChannelAdapter):
    #: H057: ``() -> (everyone's menu, (owner chat id, owner's menu) | None)``, set by the
    #: hub's wiring; None publishes nothing.
    command_menu: Optional[Callable[[], tuple]] = None
    #: H682: ``(user id) -> entries``, what that person may run in their direct chat, set by the
    #: hub's wiring and called off the event loop; None offers nothing.
    inline_catalogue: Optional[Callable[[int], tuple]] = None
    #: Whether @BotFather has inline mode on for this bot (getMe); None until Telegram said.
    _answers_inline: Optional[bool] = None
    _via = transport.DIRECT
    # H116 defaults, so a channel built without __init__ (tests) behaves as before.
    _cursor_store = None
    _cursor_name: Optional[str] = None
    _catching_up = False
    _backfill: Optional[BackfillBudget] = None
    _started_wall: Optional[float] = None
    _cutoff: Optional[float] = None
    _held: tuple = ()
    #: Taken before this catch-up began and not handed over: judged again with it.
    _held_before: tuple = ()
    #: H683: the replies written in place right now, as ``(chat, message id)``.
    _writing: frozenset = frozenset()
    _waiting_signs: set | frozenset = frozenset()
    _look_back = False
    #: How far Telegram's clock is ahead of this host's, in seconds, as its last answer said.
    _clock_ahead: float = 0.0
    #: ``(text) -> bool``: whether the owner made *text* start a new conversation; the hub sets it.
    is_reset_text: Optional[Callable[[str], bool]] = None
    descriptor = SHIPPED["telegram"]
    #: When the bot was last asked who it is (:meth:`_identify`), on the line's clock.
    _asked_identity_at: Optional[float] = None

    def __init__(self, token: str, handler: Optional[Callable] = None,
                 allowed_user_ids: Optional[list[int]] = None,
                 group_policy: Optional[GroupPolicy] = None,
                 pairing=None, pending_reply_handler: Optional[Callable] = None,
                 pending_callback_handler: Optional[Callable] = None,
                 pre_turn_interrupt: Optional[Callable] = None,
                 pre_turn_refused: Optional[Callable] = None,
                 connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT,
                 inbound: Optional[inbound_policy.InboundPolicy] = None):
        super().__init__("telegram", handler)
        #: H111: the owner's rules by chat, topic and hour; the hub hands in the gateway's.
        self.inbound = inbound or inbound_policy.InboundPolicy()
        #: G16 (H070): the bound ``kernel.authorize`` a MEDIA: attachment crosses when the
        #: Action Kernel is on (web.py binds it). None while the kernel is on refuses it.
        self.media_kernel: Optional[Callable] = None
        #: H107: ``(chat_id, item, path=, topic=) -> result`` queues the owner's approval of one
        #: file (ChannelReplyBroker.request_file), and whether a chat is the owner's own now.
        #: Unset, a file that needs approval is refused and an approved one is not sent.
        self.media_request: Optional[Callable] = None
        self.is_owner_chat: Optional[Callable] = None
        self.pending_reply_handler = pending_reply_handler
        self.pending_callback_handler = pending_callback_handler
        self.pre_turn_interrupt = pre_turn_interrupt
        # H058: a probe (Gateway.pre_lane_refused) for a command its sender may not run here.
        self.pre_turn_refused = pre_turn_refused
        self._pending_callback_generation = object()
        self._pending_callback_fast: dict[str, asyncio.Task] = {}
        self._inline_fast: dict[int, asyncio.Task] = {}      # H682: one query a person, the last one
        # H117: a burst from one sender (a split message, an album, a photo then its
        # question) is held for the batch window and handed over as one turn.
        self._batch = Coalescer(*configured())
        self._batch_session_meta: dict = {}
        self._waiting_signs: set = set()    # H683: the signs of messages that wait for their turn
        self._waiting: set[int] = set()     # H116: the updates taken whose turn has not begun
        #: Until when no typing sign and no reaction goes to a chat that Telegram asked to wait for.
        self._signs_rest: dict = {}
        self.token = token
        self.api_base = f"https://{TELEGRAM_API_HOST}/bot{token}"
        self._connect_timeout_seconds = channel_connect_timeout(connect_timeout_seconds)
        self._open_client()
        self.allowed_users = allowed_user_ids or []
        # Hermes absorption 0.4: what to do with a message that arrives in a group.
        # Default is fail-closed — answer only when mentioned or replied to.
        self.group_policy = group_policy or GroupPolicy()
        # The bot's own identity, learned from getMe at start; mention and reply
        # detection need it, and without it a group message is never "addressed".
        self._bot_id: Optional[int] = None
        self._bot_username: Optional[str] = None
        self._verified_bot_generation: str | None = None
        self._offset = 0
        # H116: the offset is kept in the reliability store while start() runs the channel,
        # so a restart resumes where it stopped; a poll loop run without start() keeps it
        # in memory only. While catching up after a start, old messages are bounded and
        # queued button taps are refused (see backfill.py).
        self._cursor_store = None
        self._cursor_name: Optional[str] = None
        self._catching_up = False
        self._backfill: Optional[BackfillBudget] = None
        self._started_wall: Optional[float] = None
        # H100: the shared reconnect ladder (reconnect.py) instead of a flat 3 s.
        self._backoff = Backoff()
        self._poll_circuit = PollingCircuit()
        self._poll_task = None
        self._identity_task: asyncio.Task | None = None
        self._poll_claim = None
        self._menu_refresh_task: asyncio.Task | None = None
        self._menu_request_counter = 0
        self._menu_latest_guard: Callable[[], bool] | None = None
        self._owner_once_generation: str | None = None
        self._owner_once_fast: dict[str, asyncio.Task] = {}
        self._owner_once_denial_fast: dict[tuple[int, int], asyncio.Task] = {}
        self._consent_fast: dict[str, asyncio.Task] = {}
        self._consent_denial_fast: dict[tuple[int, int], asyncio.Task] = {}
        # Registration-owned hooks; the channel does not decide owner identity.
        self.owner_once_pending: Optional[Callable] = None
        self.on_owner_once_callback: Optional[Callable] = None
        self.owner_once_denial_pending: Optional[Callable] = None
        self.on_owner_once_denial_reply: Optional[Callable] = None
        self.on_owner_once_stop: Optional[Callable] = None
        self.consent_pending: Optional[Callable] = None
        self.on_consent_callback: Optional[Callable] = None
        #: H487 — a tap that shows a request or answers it (``apc:``), beside the chat's lane.
        self.on_card_callback: Optional[Callable] = None
        self._card_fast: dict[str, asyncio.Task] = {}
        self.consent_denial_pending: Optional[Callable] = None
        self.on_consent_denial_reply: Optional[Callable] = None
        self.on_consent_stop: Optional[Callable] = None
        # Decision-inbox callback: on_callback(task_id, action, chat_id=..., user_id=...)
        self.on_callback: Optional[Callable] = None
        self.on_decision_reason: Optional[Callable] = None
        # H487 x H117: decision_reason_pending(chat_id=, user_id=, reply_to_message_id=) says,
        # without side effects, whether on_decision_reason would consume a reply right now
        # (AutonomyCoordinator.would_consume_reason_reply). The poll loop decides with it,
        # never with the hook; with none wired it claims nothing, and the hook then sees
        # only replies read while a reason prompt is still being posted to their chat.
        self.decision_reason_pending: Optional[Callable] = None
        # H117: decision_reason_clock() reads the decision inbox's own clock
        # (AutonomyCoordinator.reason_clock). The poll loop reads it once per getUpdates page,
        # as the page comes back, and stamps a claimed reply from that reading (see
        # _reason_arrival); the stamp goes to on_decision_reason as ``received_at``, so the
        # reason window is judged by when the reply arrived, not when the chat's lane (or the
        # poll loop) got to it, as far as this host's clock and Telegram's agree (see
        # _reason_arrival). With none wired the hook is called without it and judges the
        # reply when it runs.
        self.decision_reason_clock: Optional[Callable] = None
        # When the last getUpdates page came back, on that clock (None before the first page
        # or after a failed reading): how far back the next page may move a reply's stamp. A
        # page cut short by an error gives it back (see _poll_loop).
        self._last_page_at: Optional[float] = None
        # The host's wall clock, which a Telegram ``date`` (Unix seconds) is compared with.
        self._wall_clock: Callable[[], float] = time.time
        self._reason_clock_failing = False
        # H487 x H117: chats a decision-reason prompt is being posted to, with how many.
        # Until Telegram answers, the prompt's message id is unknown, so a reply in that
        # chat may be answering it and is classified behind it (see _handle_update).
        self._reason_prompts_posting: dict = {}
        # The process's ONE `SenderPairing` — the object the gateway gates on and
        # the pairing router mints and revokes deeplinks from; `web.py` hands it
        # in. It is never built here: a second store over the same file is not a
        # second view of it, and whichever saves last writes the other's spent
        # links back to disk — a link redeemed here would pair a second phone
        # after the owner's store next saved. None means "not wired", and
        # `_maybe_pair_deeplink` then refuses to pair rather than opening its own.
        self._pairing = pairing
        # H108 second half: reads an inbound photo over a *proven-local* vision
        # model. Built on first use from the environment, so a deployment with
        # no local VLM costs nothing and simply refuses with a reason.
        self._image_reader: Optional[InboundImageReader] = None
        self._document_reader: Optional[InboundDocumentReader] = None
        self._video_reader: Optional[InboundVideoReader] = None
        self._sticker_captioner = StickerCaptioner()
        # The same shape for a voice note, transcribed on the host's own speech
        # engine. Built on first use; a host without one simply refuses.
        self._voice_reader: Optional[InboundVoiceReader] = None
        # H071, the spoken half: a delivered reply becomes a voice note too when
        # this chat asked for it with `/voice`. Built on first use; a host with
        # no speech engine refuses with a reason and the text still lands.
        self._speaker: Optional[SpokenReply] = None
        # Injectable per-chat mode store; production uses the process-wide one.
        self._voice_modes: Optional[voice_mode.VoiceModeStore] = None
        # Chats whose current turn arrived as a voice note. The reply answering
        # it (the first one sent inside that turn, see _RUNNING_TURN) consumes the
        # mark, which is how "voice for voice" tells a spoken question from a typed one.
        self._voice_turns: set = set()
        # H528: the voice notes being made now, as ``(chat, topic, who the answer is for, task)``.
        self._readings: set[tuple[str, str, str, asyncio.Task]] = set()
        # H677: chats whose NEXT delivered turn was a voice note. The mark is taken
        # when the note is read, but with chat lanes an earlier turn of the chat may
        # still be running then; the turn carries the mark into its lane and sets it
        # only when it runs, so that earlier reply is not the one spoken. Keyed by
        # (chat, sender) like H117's batches: in a group another member's older batch
        # flushes first and must not take it.
        self._voice_pending: set = set()
        self._ephemeral_deletes = EphemeralDeletes()

    def _open_client(self) -> None:
        """The one Bot API client, on the way the owner chose for this channel now (H101)."""
        self._via = transport.route("telegram")
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(15.0, connect=self._connect_timeout_seconds),
            event_hooks={"request": [_bot_api_only, self.line.gate], "response": [transport.note_token]}, **transport.client_options("telegram"))

    @property
    def line(self) -> Line:
        """This channel's line to the Bot API (made on first use, like the ladder)."""
        found = self.__dict__.get("_line")
        if found is None:
            found = self.__dict__["_line"] = Line()
        return found

    def _poll_lifecycle_lock(self) -> asyncio.Lock:
        # Some lifecycle harnesses build a minimal adapter with __new__; its stop
        # still needs the same serialization without relying on __init__ fields.
        lock = getattr(self, "_poll_start_stop_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._poll_start_stop_lock = lock
        return lock

    def set_token(self, token: str) -> None:
        """H254 — the token the next start uses. Only while stopped: a session belongs to
        the token it was opened with. Another bot's saved offset does not carry over."""
        if self._running:
            raise RuntimeError("telegram channel is running")
        if str(token).partition(":")[0] != str(self.token).partition(":")[0]:
            self._offset = 0
        self.token = token
        self.api_base = f"https://{TELEGRAM_API_HOST}/bot{token}"

    def adopt_settings(self, *, allowed_user_ids: list[int], group_policy: GroupPolicy,
                       connect_timeout_seconds: float) -> None:
        """H017 — who the channel hears and how long it may take to open, as set now."""
        self.allowed_users = allowed_user_ids
        self.group_policy = group_policy
        self._connect_timeout_seconds = channel_connect_timeout(connect_timeout_seconds)

    async def start(self):
        async with self._poll_lifecycle_lock():
            await self._start_locked()

    async def _start_locked(self):
        """Claim startup and getUpdates polling, not outbound sends or auxiliary tasks."""
        if self._running:
            return
        if not credential_is_configured(self.token):
            self.health.failed_fatally("invalid_credential")
            logger.warning("Telegram startup refused: credential is missing or a placeholder")
            return
        if transport.problem("telegram") is not None:
            # H101: never a direct connection in place of the proxy the owner asked for.
            self.health.failed_fatally("invalid_proxy")
            logger.warning("Telegram startup refused: TELEGRAM_PROXY is not a usable proxy address")
            return
        if getattr(self, "_poll_claim", None) is not None:
            self.health.failed_fatally("polling_cleanup_required")
            logger.warning("Telegram startup refused: prior polling cleanup incomplete")
            return
        from .polling_claims import ClaimUnavailable, acquire_telegram_claim

        try:
            claim = acquire_telegram_claim(self.token)
        except ClaimUnavailable as exc:
            reason = "polling_claim_busy" if exc.reason == "busy" else "polling_claim_unavailable"
            self.health.failed_fatally(reason)
            logger.warning("Telegram startup refused: polling claim unavailable")
            return
        self._poll_claim = claim
        try:
            await self._start_claimed()
        except BaseException:
            # The acquired claim remains owned until stop actually completes.
            self._running = False
            raise

    async def _start_claimed(self):
        if self.client.is_closed:
            self._open_client()
        if self._ephemeral_deletes._closed:
            self._ephemeral_deletes = EphemeralDeletes()
        self._pending_callback_generation = object()
        self._owner_once_generation = uuid.uuid4().hex
        generation = self._owner_once_generation
        self._bot_id = None
        self._bot_username = None
        self._verified_bot_generation = None
        self._asked_identity_at = self.line.clock()
        self.line.heal()                    # a cut never outlives the run of the channel it was made in
        self.health.starting()
        self._ladder().reset()
        self._poll_circuit.reset()
        self._resume_offset()
        self._running = True
        identity_task = asyncio.create_task(self._get_me(), name="telegram-identity")
        self._identity_task = identity_task
        done, _ = await asyncio.wait({identity_task}, timeout=self._connect_timeout_seconds)
        if not done:
            # A late HTTP response has no route to identity/menu/poller binding.
            # Keep the task and claim until stop joins this exact request.
            self._running = False
            self.health.failed_fatally("connect_timeout")
            logger.warning("Telegram startup identity timed out")
            return
        me = await identity_task
        self._identity_task = None
        if not self._running or self._owner_once_generation != generation:
            return
        if not self._adopt_identity(me, generation):
            logger.warning(
                "Telegram getMe failed — the bot cannot recognise its own mentions, so "
                "group messages will be dropped until it can"
            )
        await self.publish_command_menu()
        self._keep_polling(self._poll_loop())
        logger.info("Telegram channel started")

    def _adopt_identity(self, me, generation) -> bool:
        if not (me and type(me.get("id")) is int and me["id"] > 0):
            return False
        self._bot_id = me["id"]
        self._bot_username = me.get("username")
        self._answers_inline = me.get("supports_inline_queries") is True
        self._verified_bot_generation = generation
        logger.info(f"Telegram bot connected: {me.get('username', '?')}")
        return True

    async def _identify(self) -> None:
        """H100: a hub that started without a network learns who its bot is once Telegram answers,
        and publishes the command menu then; until it does, it asks every half minute."""
        generation, now = self._owner_once_generation, self.line.clock()
        if (self._bot_id is not None or generation is None or self._asked_identity_at is None
                or now - self._asked_identity_at < IDENTITY_AGAIN_S):
            return
        self._asked_identity_at = now
        if self._adopt_identity(await self._get_me(), generation):
            await self.publish_command_menu()

    def _keep_polling(self, polling) -> None:
        """Run *polling* as the poll task. H100: a poll loop that ends while the channel runs is a
        lost connection: it is shown, and begins again after the next wait of the ladder."""
        task = asyncio.create_task(polling, name="telegram-poll")
        self._poll_task = task
        task.add_done_callback(self._poll_ended)

    def _poll_ended(self, task: asyncio.Task) -> None:
        failure = None if task.cancelled() else task.exception()
        if not self._running or self._poll_task is not task:
            return
        if task.cancelled() and task.cancelling():      # ended on purpose (the hub's loop closes): say so, no more
            self.health.stopped("poller_cancelled")
            return
        wait = self._ladder().failure()
        self.health.retrying("poller_exited", wait)
        logger.error("Telegram poll loop ended by itself (%s); it starts again in %.0f s",
                     type(failure).__name__ if failure is not None else
                     "something it waited for was cancelled" if task.cancelled() else "no error", wait)
        self._keep_polling(self._poll_again(wait))

    async def _poll_again(self, wait: float) -> None:
        self._enter_catch_up()
        await _backoff_sleep(wait)
        await self._poll_loop()

    def _menu_publication_lock(self) -> asyncio.Lock:
        # A few direct adapter fixtures use __new__; publication still serializes.
        lock = getattr(self, "_menu_publish_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._menu_publish_lock = lock
        return lock

    def request_command_menu_refresh(self, *, guard: Callable[[], bool]) -> asyncio.Task | None:
        """Coalesce committed registry changes into one owned menu publication task."""
        generation = getattr(self, "_owner_once_generation", None)
        if (not callable(guard) or not getattr(self, "_running", False)
                or getattr(self, "_poll_claim", None) is None or not generation
                or getattr(self, "_verified_bot_generation", None) != generation):
            return None
        try:
            if guard() is not True:
                return None
        except Exception:
            return None
        self._menu_request_counter = getattr(self, "_menu_request_counter", 0) + 1
        self._menu_latest_guard = guard
        task = getattr(self, "_menu_refresh_task", None)
        if task is None or task.done():
            task = asyncio.create_task(self._refresh_command_menu(generation),
                                       name="telegram-command-menu-refresh")
            self._menu_refresh_task = task
            task.add_done_callback(lambda done: done.cancelled() or done.exception())
        return task

    async def _refresh_command_menu(self, generation: str) -> bool:
        result = False
        while True:
            counter = self._menu_request_counter
            guard = self._menu_latest_guard

            def current(guard=guard) -> bool:
                if (not getattr(self, "_running", False)
                        or getattr(self, "_poll_claim", None) is None
                        or getattr(self, "_owner_once_generation", None) != generation
                        or getattr(self, "_verified_bot_generation", None) != generation):
                    return False
                try:
                    return guard() is True
                except Exception:
                    return False

            if not current():
                if self._menu_request_counter != counter:
                    continue
                return False
            result = await self.publish_command_menu(guard=current)
            if self._menu_request_counter != counter:
                continue
            return result if current() else False

    async def publish_command_menu(self, *, guard: Callable[[], bool] | None = None) -> bool:
        """H057: the command menu Telegram shows under "/" — the commands everyone may
        run in the default scope, and every command in the owner's own chat. Best effort:
        a failure is logged and the bot runs without a menu. True when every call landed."""
        async with self._menu_publication_lock():
            provider = self.command_menu
            if not callable(provider):
                return False
            try:
                if guard is not None and guard() is not True:
                    return False
                everyone, _owner = provider()
                # The default scope is always only the provider's guest projection.
                if guard is not None and guard() is not True:
                    return False
                response = await self._post(f"{self.api_base}/setMyCommands",
                                            json={"commands": list(everyone or [])})
                ok = self._method_accepted(response)
                # An owner may have moved while the default POST was in flight.
                # Reproject the recipient immediately before the scoped POST.
                if guard is not None and guard() is not True:
                    return False
                _everyone, owner = provider()
                if owner:
                    chat_id, owner_menu = owner
                    if type(chat_id) is int and owner_menu:
                        if guard is not None and guard() is not True:
                            return False
                        response = await self._post(
                            f"{self.api_base}/setMyCommands",
                            json={"commands": list(owner_menu),
                                  "scope": {"type": "chat", "chat_id": chat_id}})
                        ok = self._method_accepted(response) and ok
                if not ok:
                    logger.warning("Telegram did not accept the command menu")
                return ok
            except Exception as exc:
                logger.warning("Telegram command menu not published: %s", type(exc).__name__)
                return False

    @staticmethod
    def _method_accepted(response) -> bool:
        """The Bot API said yes: an HTTP success whose body does not say ``ok: false``."""
        if not getattr(response, "is_success", False):
            return False
        try:
            body = response.json()
        except Exception:
            return True
        return not isinstance(body, dict) or body.get("ok") is not False

    async def stored_command_menu(self, chat_id: int | None = None) -> Optional[list[dict]]:
        """The menu Telegram holds: the default one, or the one of a single chat. None without an answer."""
        scope = {"type": "chat", "chat_id": chat_id} if chat_id is not None else {"type": "default"}
        try:
            response = await self._post(f"{self.api_base}/getMyCommands", json={"scope": scope})
            body = response.json() if response.is_success else None
        except Exception as exc:
            logger.warning("Telegram command menu not read back: %s", type(exc).__name__)
            return None
        rows = body.get("result") if isinstance(body, dict) and body.get("ok") is True else None
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else None

    async def open_topic(self, chat_id: int, name: str) -> tuple[int | None, str]:
        """Open a topic in a group: its number, or None and why Telegram opened none."""
        try:
            resp = await self._post(f"{self.api_base}/createForumTopic", json={"chat_id": chat_id, "name": name})
            body = resp.json()
        except Exception as exc:            # its text can name the request's address
            return None, type(exc).__name__
        result = body.get("result") if isinstance(body, dict) and body.get("ok") is True else None
        topic = result.get("message_thread_id") if isinstance(result, dict) else None
        return (topic, "") if type(topic) is int and topic > 0 else (None, f"HTTP {resp.status_code}")

    def _resume_offset(self) -> None:
        """H116 — read the saved offset (if any) and arm the bounded catch-up."""
        import hashlib

        self._cursor_store = delivery_ledger.store()
        self._cursor_name = "telegram:" + hashlib.sha256(str(self.token).encode()).hexdigest()[:16]
        saved = None
        if self._cursor_store is not None:
            try:
                saved = self._cursor_store.cursor(self._cursor_name)
            except Exception:
                logger.warning("Telegram saved offset unreadable; resuming from Telegram's queue")
        if saved is not None and saved.isdigit() and int(saved) > self._offset:
            self._offset = int(saved)
        self._waiting = set()                       # the lanes of the last run are closed
        self._started_wall = time.time()
        self._enter_catch_up()

    def _save_offset(self) -> None:
        store, name = self._cursor_store, self._cursor_name
        if store is None or name is None:
            return
        try:
            store.set_cursor(name, str(self._offset))
        except Exception:
            logger.warning("Telegram offset not saved")

    def _take(self, up) -> None:
        """H116 — move the read position past *up* before anything of it is handled. A message
        Nerva would answer is kept in the same write until its turn begins (:mod:`.unbegun`)."""
        self._offset = up["update_id"] + 1
        kept = self._copy_to_keep(up) if self._cursor_store is not None else None
        body = unbegun.sealed(kept) if kept is not None else None
        if body is None:
            self._save_offset()
            return
        try:
            self._cursor_store.take_update(self._cursor_name, str(self._offset), up["update_id"], body)
        except Exception:
            logger.warning("Telegram message not kept for a restart", exc_info=True)
            self._save_offset()

    def _copy_to_keep(self, up) -> Optional[dict]:
        """*up* as it is kept, or None: its sender is one Nerva answers, and in a room it is meant
        for the bot. Of a command only the name is left."""
        try:
            key = next(k for k in _MESSAGE_KEYS if isinstance(up.get(k), dict))
            msg = _in_real_topic(up[key])
            field = "text" if isinstance(msg.get("text"), str) else "caption"
            words, uid = msg.get(field) or "", msg["from"]["id"]
            if key != "message" and "location" in msg or not self._answers_sender(uid):
                return None
            decision = self._gate(msg, uid, words)
            if decision.action != ANSWER:
                return None
            if looks_like_command(decision.text):
                name = decision.text.split(None, 1)[0]
                if msg["chat"].get("type", "private") != "private" and self._bot_username:
                    name = f"@{self._bot_username} {name}"      # still meant for the bot when it is read back
                msg = {**msg, field: name, "entities": [], "caption_entities": []}
            return {"update_id": up["update_id"], key: msg}
        except (KeyError, TypeError, ValueError, StopIteration):
            return None         # no message, or one without a sender

    def _still_waiting(self) -> set:
        """The updates that wait in this process for their turn."""
        return self.__dict__.setdefault("_waiting", set())

    def _begun(self, numbers) -> None:
        """The turns of these updates begin now, or none ever will: a restart brings none of them back."""
        numbers = [number for number in numbers if type(number) is int]
        self._still_waiting().difference_update(numbers)
        if self._cursor_store is None or not numbers:
            return
        try:
            self._cursor_store.begun(self._cursor_name, numbers)
        except Exception:
            logger.warning("Telegram message still kept for a restart", exc_info=True)

    def _taken_before(self) -> list:
        """What was taken before this catch-up and never handed over: by an earlier run of the hub,
        or held when the line was lost again."""
        self._look_back = False                     # once a catch-up: what it takes itself is no part of it
        before, self._held_before = list(self._held_before), ()
        here = {up.get("update_id") for up in before}
        try:
            rows = ([] if self._cursor_store is None
                    else self._cursor_store.left_unbegun(self._cursor_name, but=here | self._still_waiting()))
        except Exception:
            logger.warning("Telegram messages of the last run unreadable", exc_info=True)
            rows = []
        return sorted([*unbegun.opened(rows), *before], key=lambda up: up["update_id"])

    async def _handle_taken(self, up, page, *, fresh: bool = True) -> None:
        """One update that was taken. Unless its turn now waits in its chat, it is done with.
        *fresh*: it came while the channel was reading, so only its age can make it late."""
        try:
            if not (fresh and await self._take_late(up, page)):
                await self._handle_update(up, page)
        except Exception:
            self._begun([up.get("update_id")])
            raise
        if up.get("update_id") not in self._still_waiting():
            self._begun([up.get("update_id")])

    async def stop(self):
        async with self._poll_lifecycle_lock():
            await self._stop_locked()

    async def _stop_locked(self):
        """Retain the poll claim until identity/poller settle and the client closes."""
        self._running = False
        self.health.stopped()
        self._pending_callback_generation = None
        generation = getattr(self, "_owner_once_generation", None)
        self._owner_once_generation = None
        self._verified_bot_generation = None
        self._bot_id = None
        stop_hook = getattr(self, "on_owner_once_stop", None)
        if generation is not None and stop_hook is not None:
            try:
                stop_hook(generation)
            except Exception:
                logger.warning("Owner-once stop hook failed", exc_info=True)
        consent_stop = getattr(self, "on_consent_stop", None)
        if generation is not None and consent_stop is not None:
            try:
                consent_stop(generation)
            except Exception:
                logger.warning("Reusable-consent stop hook failed", exc_info=True)
        fast = tuple(getattr(self, "_owner_once_fast", {}).values())
        fast += tuple(getattr(self, "_owner_once_denial_fast", {}).values())
        fast += tuple(getattr(self, "_consent_fast", {}).values())
        fast += tuple(getattr(self, "_consent_denial_fast", {}).values())
        fast += tuple(getattr(self, "_pending_callback_fast", {}).values())
        fast += tuple(getattr(self, "_card_fast", {}).values())
        fast += tuple(getattr(self, "_inline_fast", {}).values())
        for task in fast:
            task.cancel()
        if fast:
            await asyncio.wait(fast, timeout=LANE_DRAIN_BUDGET)
        if hasattr(self, "_owner_once_fast"):
            self._owner_once_fast.clear()
        if hasattr(self, "_owner_once_denial_fast"):
            self._owner_once_denial_fast.clear()
        if hasattr(self, "_consent_fast"):
            self._consent_fast.clear()
        if hasattr(self, "_consent_denial_fast"):
            self._consent_denial_fast.clear()
        if hasattr(self, "_pending_callback_fast"):
            self._pending_callback_fast.clear()
        if hasattr(self, "_card_fast"):
            self._card_fast.clear()
        if hasattr(self, "_inline_fast"):
            self._inline_fast.clear()
        if self._poll_task:
            self._poll_task.cancel()
            # H117: the cancel lands at one of the loop's awaits, so the hand-over at its
            # end never runs; once the loop has let go, what is held goes out here.
            await asyncio.wait({self._poll_task})
            await self._flush_all_turns()
        identity_task = getattr(self, "_identity_task", None)
        if identity_task is not None:
            # asyncio.wait does not forward a cancelled stop into the request.
            # A later stop can join the same task and only then release the claim.
            await asyncio.wait({identity_task})
            if not identity_task.cancelled():
                identity_task.exception()
            self._identity_task = None
        menu_task = getattr(self, "_menu_refresh_task", None)
        if menu_task is not None:
            # No new POST can start after the generation fence above. Do not
            # cancel an HTTP request whose physical settlement is unconfirmed.
            await asyncio.wait({menu_task})
            if not menu_task.cancelled():
                menu_task.exception()
            if self._menu_refresh_task is menu_task:
                self._menu_refresh_task = None
        await self.close_lanes(LANE_DRAIN_BUDGET)
        # A message whose turn never came is not marked as being worked on while the hub is off.
        signs, self._waiting_signs = self._waiting_signs, set()
        await asyncio.gather(*(sign.close() for sign in signs))
        self._sticker_captioner.clear()
        if not await self._ephemeral_deletes.aclose(timeout=LANE_DRAIN_BUDGET):
            logger.warning("Telegram ephemeral deletion did not finish within the shutdown budget")
        await self.client.aclose()
        if not self._poll_circuit.reset():
            self.health.failed_fatally("polling_cleanup_required")
            raise RuntimeError("Telegram polling cleanup unconfirmed")
        claim = getattr(self, "_poll_claim", None)
        if claim is not None:
            claim.release()
            self._poll_claim = None
        logger.info("Telegram channel stopped")

    async def send(self, message: str, chat_id: int = None, **kwargs) -> SendResult:
        """Deliver *message* as one or more Telegram messages the owner will actually see.

        The reply is chunked to Telegram's cap on the source and each chunk is rendered to
        the HTML subset Telegram accepts, with only balanced markers turned into markup. If
        Telegram still rejects a chunk's markup (HTTP 400), the same chunk is sent again as
        plain text — the words always arrive; the formatting is best effort. The answer is
        ``sent`` only when every chunk was delivered, in order; a chunk that surely did not
        arrive is sent again by the common rule (``with_retry``), never the chunks before it.

        ``plain=True`` sends every chunk as it is, never rendered and with no link
        preview: a notice whose text came from outside (a webhook's sender) must not
        become markup, least of all a link that hides its address.
        """
        cid = chat_id or kwargs.get("chat_id")
        if not cid:
            logger.warning("No chat_id provided for Telegram send")
            return SendResult.refused("not_sent")
        topic = kwargs.pop("message_thread_id", None)
        if topic is not None:
            if type(topic) is not int or topic <= 0:
                return SendResult.refused("not_sent")
            with self._in_topic(cid, topic):
                return await self.send(message, chat_id=cid, **kwargs)
        plain = kwargs.get("plain") is True
        if isinstance(message, EphemeralReply):
            default = get_value("display", "ephemeral_system_ttl", 0) if message.ttl_seconds is None else 0
            ttl = ephemeral_ttl(message, default=default)
            for index, piece in enumerate(chunk(message.text, self.descriptor.max_message_length)):
                if not await self.with_retry(functools.partial(
                        self._send_ephemeral_chunk, cid, piece, plain=plain, ttl=ttl)):
                    if index:
                        delivery_ledger.note_partial()
                    return False
            # System notices neither speak nor consume a pending voice turn.
            return True
        # G16 (H070): a reply of this chat's running turn may name files it produced
        # (`MEDIA: /path` lines); they are taken out of the words and attached after them.
        message, media = self._take_media(cid, message, plain=plain)
        if media and not str(message or "").strip():
            return await self._deliver_media(cid, media)
        for index, piece in enumerate(chunk(str(message or ""), self.descriptor.max_message_length)):
            sent = await (self._send_plain_chunk if plain else self._send_chunk)(cid, piece)
            if not sent:
                if index:
                    # H081: earlier parts arrived; the ledger records a partial delivery.
                    delivery_ledger.note_partial()
                return False
        if media:
            await self._deliver_media(cid, media)
        # The words are delivered; a voice note follows only if this chat asked.
        # `voice=False` marks a service line (a transcript echo, an unreadable-attachment
        # notice, a pairing reply, a reason acknowledgement) that is never spoken and
        # never takes the voice mark of a voice-note turn running in the chat. Any other
        # send takes that mark only from inside the turn itself (see _after_reply). A reply
        # with a footer (FootedReply: the recall indicator, the turn's notices) is spoken
        # without it — those lines are status for reading, not part of the answer.
        await self._after_reply(cid, spoken_text(message), speak=kwargs.get("voice", True))
        return True

    async def _send_ephemeral_chunk(self, cid, piece: str, *, plain: bool, ttl: int) -> bool:
        """Schedule removal only of the exact bot message acknowledged by sendMessage."""
        try:
            topic = self._topic_args(cid)
            body = {"chat_id": cid, "text": piece, **topic}
            if plain:
                body["link_preview_options"] = {"is_disabled": True}
            else:
                body.update(text=to_telegram_html(piece), parse_mode="HTML")
            response = await self._post(self.api_base + "/sendMessage", json=body)
            if not plain and response.status_code == 400 and not _topic_is_gone(response):
                response = await self._post(self.api_base + "/sendMessage", json={
                    "chat_id": cid, "text": to_plain(piece), **topic})
            response.raise_for_status()
            message_id = _message_id_of(response)
            if not message_id:
                delivery_ledger.note_unconfirmed_ack()
                return False
            delivery_ledger.note_message_id(message_id)

            client = self.client

            async def delete():
                if client.is_closed:
                    return False
                response = await client.post(self.api_base + "/deleteMessage", json={
                    "chat_id": cid, "message_id": message_id})
                response.raise_for_status()
                body = response.json()
                return isinstance(body, dict) and body.get("ok") is True and body.get("result") is True

            self._ephemeral_deletes.schedule(ttl, delete)
            return True
        except Exception as exc:
            delivery_ledger.note_send_failure(exc=exc)
            logger.warning("Telegram system notice delivery failed: %s", type(exc).__name__)
            return False

    @staticmethod
    def _scheduled_target(chat_id, message_thread_id) -> Optional[dict]:
        """The Bot API fields of a bound chat and its topic, or None when either is malformed."""
        if type(chat_id) is not int or not chat_id:
            return None
        if message_thread_id is None:
            return {'chat_id': chat_id}
        if type(message_thread_id) is not int or message_thread_id <= 0:
            return None
        return {'chat_id': chat_id, 'message_thread_id': message_thread_id}

    async def send_scheduled_text(self, text: str, *, chat_id: int,
                                  message_thread_id: Optional[int] = None) -> SendResult:
        """One bounded plain-text request, without fallback, resends or exception logging: the
        job keeps the state of this delivery and decides about another try itself."""
        target = self._scheduled_target(chat_id, message_thread_id)
        if not isinstance(text, str) or not 0 < len(text) <= 2000 or target is None:
            return SendResult.refused("not_sent")

        async def post() -> bool:
            response = await self._post(self.api_base + '/sendMessage',
                                              json={**target, 'text': text})
            if not response.is_success:
                delivery_ledger.note_send_failure(status=response.status_code)
            return self._scheduled_ack(response)

        return await turn_answers.reported(self.channel_id, chat_id, text, post)

    @classmethod
    def _scheduled_ack(cls, response) -> bool:
        return cls._acknowledged(response) if response.is_success else False

    @staticmethod
    def _acknowledged(response) -> bool:
        """Whether an accepted request names the message it made; its id goes with the result."""
        message_id = _message_id_of(response)
        if message_id <= 0:
            delivery_ledger.note_unconfirmed_ack()
            return False
        delivery_ledger.note_message_id(message_id)
        return True

    async def send_media(self, data: bytes, *, mime: str, filename: str, chat_id: int,
                         message_thread_id: Optional[int] = None) -> SendResult:
        """Send captured bounded bytes to an already-bound chat, as what they are: a photo, a
        video, a voice note or a document. Never retried when it may have arrived: only a kind
        Telegram refuses outright (400) is sent once more, as a plainer one."""
        import re
        from ..artifact_store import MAX_UPLOAD, sniff

        target = self._scheduled_target(chat_id, message_thread_id)
        if (not isinstance(data, bytes) or not 0 < len(data) <= MAX_UPLOAD
                or target is None
                or not isinstance(filename, str)
                or not re.fullmatch(r'(?:ba-[a-f0-9]{32}|md-[a-f0-9]{12}|[a-f0-9]{32})', filename)):
            return SendResult.refused("not_sent")
        try:
            if sniff(data) != mime:
                return SendResult.refused("not_sent")
        except ValueError:
            return SendResult.refused("not_sent")

        item = media_delivery.DeliverableFile(filename + ARTIFACT_SUFFIX.get(mime, ''), data, mime,
                                              hashlib.sha256(data).hexdigest())

        async def post() -> bool:
            return await self._post_item({key: str(value) for key, value in target.items()}, item,
                                         resend=False)

        return await turn_answers.reported(self.channel_id, chat_id, f"[file: {mime}]", post)

    # ── G16 (H070): files a turn produced, attached to its reply ─────────────────

    def _take_media(self, cid, message, *, plain: bool):
        """(the message without its ``MEDIA:`` lines, the paths they name).

        Only a reply of *this chat's running turn* is read for directives: a notice from
        outside (``plain``), an ephemeral system line, a digest or another chat's send
        keeps its text exactly as written and attaches nothing."""
        if plain or isinstance(message, EphemeralReply):
            return message, []
        scope = _RUNNING_TURN.get()
        if scope is None or not scope.answers(self, cid):
            return message, []
        text = str(message or "")
        if "MEDIA:" not in text:
            return message, []
        if isinstance(message, FootedReply):
            reply, paths = media_delivery.extract_directives(message.spoken)
            footer = text[len(message.spoken.rstrip()):].strip().splitlines()
            if not paths:
                return message, []
            return (FootedReply(reply, footer) if reply.strip() else ""), paths
        cleaned, paths = media_delivery.extract_directives(text)
        return (cleaned if paths else message), paths

    def _media_recipient_allowed(self, cid) -> bool:
        """Files leave only to the owner, inside the owner's own turn (the turn principal
        the orchestrator bound for this message is the owner's)."""
        try:
            from ..orchestrator import current_principal

            principal = current_principal()
            # The owner's private chat only: in a group every member would receive the file.
            # Telegram private chats have positive ids equal to the user's; groups are negative.
            return (principal.admin is True and principal.channel == "telegram"
                    and principal.scope == "dm" and str(principal.chat or "") == str(cid)
                    and str(cid).isdigit())
        except Exception:
            return False

    def _media_kernel_denial(self, cid, item: "media_delivery.DeliverableFile", path: str) -> Optional[str]:
        """Cross the Action Kernel as a reply into this chat (``channel.reply``) when it is
        on. None = may send; otherwise why not. One the kernel leaves to the owner becomes a
        request, and the approved request sends it. The kernel off leaves the allowlist and
        the owner-only rule as the gates."""
        verdict, why = self.file_verdict(cid, item, kind="channel.reply",
                                         title=f"Attach {item.name} to a Telegram reply")
        if verdict == "grant":
            return None
        if verdict == "queue":
            return self._ask_for_file(cid, item, path)
        return why

    def file_verdict(self, cid, item: "media_delivery.DeliverableFile", *, kind: str,
                     title: str) -> tuple[str, str]:
        """What the Action Kernel says of *item* going to the chat *cid* as *kind*: ``grant``,
        ``queue`` (the owner decides) or ``deny``, and for the last one why. Off, it grants. A
        kind outside :data:`FILE_KINDS` is denied either way: nothing says how to judge it."""
        from ..kernel import Action, Verdict, kernel_enabled

        if kind not in FILE_KINDS:
            return "deny", "this is no known way to send a file"
        if not kernel_enabled():
            return "grant", ""
        kernel = self.media_kernel
        if not callable(kernel):
            return "deny", "the Action Kernel is not bound here"
        try:
            from ..action_origin import current_action_origin

            decision = kernel(Action(
                kind=kind, agent="jarvis", title=title,
                payload={"channel": "telegram", "reply": {"chat_id": cid},
                         "attachment": {"name": item.name, "mime": item.mime, "bytes": len(item.data),
                                        "sha256": item.sha256}},
                origin=current_action_origin()))
        except Exception:
            logger.warning("Attachment kernel check failed; not sent", exc_info=True)
            return "deny", "the Action Kernel could not decide"
        if decision.verdict is Verdict.GRANT:
            return "grant", ""
        if decision.verdict is Verdict.QUEUE:
            return "queue", ""
        return "deny", "the Action Kernel refused it" + (f" ({decision.reason})" if decision.reason else "")

    def request_file(self, cid, item: "media_delivery.DeliverableFile", path: str, *,
                     topic: Optional[int] = None) -> dict:
        """Ask the owner to approve that *item* goes to *cid*: the broker's answer, ``{}`` when
        there was nobody to ask."""
        if not callable(self.media_request):
            return {}
        try:
            return self.media_request(cid, item, path=media_delivery.located(path), topic=topic) or {}
        except Exception:
            logger.warning("The approval of an attachment could not be asked for", exc_info=True)
            return {}

    def _ask_for_file(self, cid, item: "media_delivery.DeliverableFile", path: str) -> str:
        queued = self.request_file(cid, item, path, topic=self._topic_args(cid).get("message_thread_id"))
        task_id = queued.get("task_id") if queued.get("ok") else None
        if type(task_id) is not int:
            return "it needs your approval, and the request could not be saved"
        return f"it waits for your approval. /approve {task_id} shows the request"

    def attachment_guidance(self) -> str:
        """How to attach a file, for a turn whose own reply will carry one: the owner's, in their
        private chat, while it runs. A turn the hub started itself delivers text only."""
        from ..session_runtime import turn_is_the_hubs_own

        scope = _RUNNING_TURN.get()
        if (scope is None or not scope.answers(self, scope.chat_id) or turn_is_the_hubs_own()
                or not self._media_recipient_allowed(scope.chat_id)):
            return ""
        return media_delivery.guidance()

    @contextlib.contextmanager
    def turn_of(self, principal, inbound: int):
        """A turn of *principal*'s chat that the hub opens itself, to check that files leave as
        they do in a reply (:mod:`.live_trial`). It opens nothing by itself: who may receive a
        file, which file, the kernel and the receipts are judged as in any turn. *inbound* names
        the turn: the same name again is the same turn, handled twice."""
        from ..action_origin import bind_turn_action_origin, reset_action_origin
        from ..kernel.budget import one_caller
        from ..orchestrator import bind_turn_principal, reset_turn_principal

        chat = int(principal.chat)
        scope = _TurnScope(self, chat)
        running = _RUNNING_TURN.set(scope)
        origin = bind_turn_action_origin("telegram")
        speaker = bind_turn_principal(principal)
        caller_ctx = (
            one_caller(f"telegram:{principal.sender or chat}")
            if not getattr(principal, "admin", False)
            else contextlib.nullcontext()
        )
        try:
            with caller_ctx, self._keyed_turn(chat, principal.sender, None, inbound):
                yield chat
        finally:
            scope.running = False
            reset_turn_principal(speaker)
            reset_action_origin(origin)
            _RUNNING_TURN.reset(running)

    @staticmethod
    def _deliverable(path):
        return media_delivery.resolve(media_delivery.located(path))

    async def checked_file(self, path: str) -> "media_delivery.DeliverableFile | media_delivery.Refusal":
        """The file at *path*, read once under every rule of ``media_delivery``, or why it stays."""
        try:
            return await asyncio.wait_for(asyncio.to_thread(self._deliverable, path),
                                          timeout=MEDIA_RESOLVE_TIMEOUT_S)
        except TimeoutError:
            return media_delivery.Refusal(media_delivery.REASON_TIMEOUT)

    @staticmethod
    def undelivered(what: str, outcome) -> str:
        """The line for a file (*what*) Telegram did not take, with the reason it gave."""
        if outcome.retry_after:
            return (f"{what} was not sent: Telegram asked to wait "
                    f"{math.ceil(outcome.retry_after)} seconds. Ask for it again after that.")
        if outcome.ambiguous:
            return f"{what} may not have arrived: Telegram did not confirm it."
        if outcome.kind in (None, "error"):
            return f"{what} could not be delivered."
        why = {"http_413": "it is too large for Telegram", "rate_limited": "Telegram asked to wait",
               "not_connected": "Telegram could not be reached"}.get(outcome.kind, "Telegram refused it")
        return f"{what} was not sent: {why}."

    async def _deliver_media(self, cid, paths: list) -> bool:
        """Attach each allowed file after the words. Refusals are told as one line, never
        with the path. True when every named file was delivered. The thread of the chat gets
        the same (:class:`turn_answers.Files`)."""
        lines: list[str] = []
        delivered_all = True
        thread = turn_answers.files_of(len(paths))
        if not self._media_recipient_allowed(cid):
            refused = "Files are sent only to the owner, in a private chat; none were attached."
            thread.refused(refused, await self.send(refused, chat_id=cid, voice=False, plain=True))
            return False
        scope = _RUNNING_TURN.get()
        keyed = turn_key.of_chat(self.channel_id, cid)
        turn = keyed.digest if keyed is not None else getattr(scope, "turn_id", None) or uuid.uuid4().hex
        store = delivery_ledger.store()
        for index, path in enumerate(paths, start=1):
            if index > media_delivery.MAX_FILES_PER_REPLY:
                lines.append(media_delivery.refusal_line(index, media_delivery.Refusal(
                    media_delivery.REASON_TOO_MANY)))
                delivered_all = False
                break
            item = await self.checked_file(path)
            if isinstance(item, media_delivery.Refusal):
                logger.info("Telegram attachment %d refused: %s", index, item.reason)
                lines.append(media_delivery.refusal_line(index, item))
                delivered_all = False
                continue
            denied = self._media_kernel_denial(cid, item, path)
            if denied:
                lines.append(f"Attachment {index} was not sent: {denied}.")
                delivered_all = False
                continue
            # H081 x G16: one receipt per file, keyed so the same file is not sent twice to
            # this chat (a retried or repeated reply attaches it once).
            delivery = None
            if store is not None:
                try:
                    delivery = store.open_delivery("telegram", cid, f"[file {item.mime} {len(item.data)}]",
                                                   key=f"media:{cid}:{turn}:{item.sha256}")
                except Exception:
                    logger.warning("Delivery ledger unavailable for an attachment", exc_info=True)
            if delivery is None:
                lines.append(f"Attachment {index} was not sent: its delivery could not be recorded.")
                delivered_all = False
                continue
            if delivery is not None and not delivery.send:
                if not delivery.already_sent:
                    # In flight, unknown or given up: say so, never claim it was delivered.
                    lines.append(f"Attachment {index} was not sent again: an earlier try may "
                                 "still arrive.")
                    delivered_all = False
                else:
                    thread.arrived(index, item.name)
                continue   # this turn already delivered it
            try:
                claimed = delivery.attempting_checked() is True
            except Exception:
                logger.warning("Attachment delivery claim unavailable", exc_info=True)
                claimed = False
            if not claimed:
                lines.append(f"Attachment {index} was not sent: its delivery claim is unavailable.")
                delivered_all = False
                continue
            outcome, token = delivery_ledger.begin_outcome()
            try:
                ok = await self.send_file(cid, item)
            except BaseException as exc:
                delivery.raised(exc)
                raise
            finally:
                delivery_ledger.end_outcome(token)
            if delivery is not None:
                delivery.finished(ok, outcome)
            if ok:
                thread.arrived(index, item.name)
            else:
                lines.append(self.undelivered(f"Attachment {index}", outcome))
                delivered_all = False
        if lines:
            told = "\n".join(lines)
            thread.refused(told, await self.send(told, chat_id=cid, voice=False, plain=True))
        return delivered_all

    async def send_file(self, cid, item: "media_delivery.DeliverableFile", *,
                        message_thread_id: Optional[int] = None) -> SendResult:
        """Post one checked file: a photo, a voice note for audio, a video, else a document.
        *message_thread_id* names the topic when no turn of that chat is running."""
        if message_thread_id is not None:
            if type(message_thread_id) is not int or message_thread_id <= 0:
                return SendResult.refused("not_sent")
            scope = _TurnScope(self, cid, message_thread_id)
            token = _TOPIC_REPLY.set(scope)
            try:
                return await self.send_file(cid, item)
            finally:
                scope.running = False
                _TOPIC_REPLY.reset(token)
        label = f"[file: {item.name}]"
        if delivery_ledger.watched():        # a reply's attachment has a receipt under its own key
            return await turn_answers.reported(self.channel_id, cid, label, lambda: self._post_file(cid, item))
        from .manager import ChannelManager

        return await ChannelManager._ledgered(self.channel_id, self, label, {"chat_id": cid}, None,
                                              lambda: self._post_file(cid, item),
                                              answer=not turn_answers.is_claimed())

    def _upload_target(self, cid) -> dict:
        return {"chat_id": str(cid), **{key: str(value) for key, value in self._topic_args(cid).items()}}

    async def _post_file(self, cid, item: "media_delivery.DeliverableFile") -> bool:
        try:
            return await self._post_item(self._upload_target(cid), item)
        except Exception as exc:
            delivery_ledger.note_send_failure(exc=exc)
            logger.warning("Telegram attachment failed: %s", type(exc).__name__)
            return False

    async def _post_item(self, target: dict, item: "media_delivery.DeliverableFile", *,
                         resend: bool = True) -> bool | SendResult:
        """One file as what its bytes are; anything Telegram refuses in that form, as a document."""
        if item.kind == "audio":
            clip = await asyncio.to_thread(audio_container.prepare_voice, item.data,
                                           declared_mime=item.mime, stem=item.name.rsplit(".", 1)[0])
            return await self._upload(target, self._clip_forms(clip),
                                      (clip.filename, clip.data, clip.mime), resend=resend)
        native = {"image": ("sendPhoto", "photo", {}), "video": ("sendVideo", "video", {})}.get(item.kind)
        if item.mime == "image/gif":
            native = ("sendAnimation", "animation", {})      # a photo of it would stand still
        elif item.kind == "image" and len(item.data) > 10 * 1024 * 1024:
            native = None                                    # Telegram's photo limit
        forms = [form for form in (native, ("sendDocument", "document", {})) if form]
        return await self._upload(target, forms, (item.name, item.data, item.mime), resend=resend)

    @staticmethod
    def _clip_forms(clip: "audio_container.VoiceClip") -> list:
        """The ways a clip may go, best first: a voice note, an audio file, a plain file. Both
        audio forms say how long it plays (H109) when its bytes do."""
        length = {} if clip.duration is None else {"duration": str(clip.duration)}
        said = {"caption": clip.caption} if clip.caption else {}
        why = {"caption": "\n".join(filter(None, (clip.caption, clip.note)))} if clip.caption or clip.note else {}
        document = ("sendDocument", "document", {})
        if clip.mode == "document":
            return [document]       # not audio by its bytes: never handed to a converter or a player
        audio = [("sendAudio", "audio", {**length, **why}), ("sendDocument", "document", why)]
        return [("sendVoice", "voice", {**length, **said}), *audio] if clip.mode == "voice" else audio

    async def _post_clip(self, cid, clip: "audio_container.VoiceClip") -> bool | SendResult:
        return await self._upload(self._upload_target(cid), self._clip_forms(clip),
                                  (clip.filename, clip.data, clip.mime))

    async def _upload(self, target: dict, forms: list, file: tuple, *, resend: bool = True) -> bool | SendResult:
        """POST *file* in the first of *forms* (``(method, field, more form fields)``) Telegram
        takes. A 400 is a definite no to that form, so the next one is tried; every other answer
        is final for the forms, and under *resend* the common rule says whether the same form goes
        again. True only for an acknowledged message."""
        status = None

        async def post(method: str, field: str, more: dict) -> bool:
            nonlocal status
            status = None
            resp = await self._post(f"{self.api_base}/{method}", data={**target, **more}, files={field: file})
            status = resp.status_code
            if not resp.is_success:
                delivery_ledger.note_send_failure(status=status)
                outcome = delivery_ledger.current_outcome()
                if outcome is not None:
                    outcome.retry_after = self._flood_wait(resp) or None
            return self._scheduled_ack(resp)

        sent: bool | SendResult = False
        for at, form in enumerate(forms):
            attempt = functools.partial(post, *form)
            sent = await self.with_retry(attempt) if resend else await attempt()
            if status != 400:
                break
            if at + 1 < len(forms):
                logger.info("Telegram refused %s for this file; trying %s", form[0], forms[at + 1][0])
        return sent

    @staticmethod
    def _flood_wait(resp) -> float:
        """How many seconds a 429 asks for; 0 for any other answer, or one that names none."""
        if resp.status_code != 429:
            return 0.0
        try:
            return classify_status(429, resp.json()).retry_after or 0.0
        except Exception:
            return 0.0

    async def _post(self, url: str, **kwargs):
        """Every Bot API call this adapter makes. H069: the text and caption of a body
        pass the outbound gate here, whatever built them (a reply, a card, a notice, an
        in-place edit), so nothing reaches Telegram that the gate has not seen."""
        from .outbound_safety import sanitize_markup, sanitize_outbound, sanitize_text

        for key in ("json", "data"):
            body = kwargs.get(key)
            if isinstance(body, dict) and any(f in body for f in ("text", "caption", "reply_markup")):
                # Review M3: inline button labels are text the chat shows, too.
                kwargs[key] = {k: (sanitize_outbound(v) if k in ("text", "caption")
                                   else sanitize_markup(v) if k == "reply_markup" else v)
                               for k, v in body.items()}
        files = kwargs.get("files")
        if isinstance(files, dict):
            # Review m4: an attachment's filename is shown in the chat (its bytes are not
            # scanned: a file the owner asked for is delivered as it is).
            kwargs["files"] = {field: (sanitize_text(part[0]) or "file", *part[1:])
                               if isinstance(part, tuple) and part and isinstance(part[0], str) else part
                               for field, part in files.items()}
        watch, mine = self.line.watch, _WIRE.get()
        logs = [log for log in (mine, watch.calls if watch is not None else None) if log is not None]
        if not logs:
            return await self.client.post(url, **kwargs)
        body = kwargs.get("json") or kwargs.get("data") or {}
        carried = next(iter((kwargs.get("files") or {}).values()), None)
        call = WireCall(url.rsplit("/", 1)[-1], str(body.get("chat_id", "")),
                        hashlib.sha256(carried[1]).hexdigest() if carried else None,
                        topic=body.get("message_thread_id"))
        for log in logs:
            log.append(call)
        try:
            resp = await self.client.post(url, **kwargs)
        except Exception as exc:
            call.never_left = delivery_ledger.classify_send_failure(exc=exc).kind == "not_connected"
            raise
        call.answered(resp, keep=mine is not None and mine.answers)
        return resp

    async def _send_chunk(self, cid, piece: str) -> SendResult:
        return await self.with_retry(lambda: self._try_chunk(cid, piece))

    async def _try_chunk(self, cid, piece: str) -> bool:
        try:
            return await self._send_message(cid, to_telegram_html(piece), plain=to_plain(piece)) > 0
        except Exception as e:
            # H081: why it failed, for the delivery ledger and the dead-target registry.
            delivery_ledger.note_send_failure(exc=e)
            logger.error("Telegram send error: %s", type(e).__name__)
            return False

    async def _send_plain_chunk(self, cid, piece: str) -> SendResult:
        return await self.with_retry(lambda: self._try_plain_chunk(cid, piece))

    async def _try_plain_chunk(self, cid, piece: str) -> bool:
        """One chunk as plain text: no parse mode, no link preview. False on any failure
        (logged by type only: an HTTP error names the URL, and the URL holds the token)."""
        try:
            resp = await self._post(f"{self.api_base}/sendMessage", json={
                "chat_id": cid, "text": piece, "link_preview_options": {"is_disabled": True},
                **self._topic_args(cid)})
            resp.raise_for_status()
            return self._acknowledged(resp)
        except Exception as e:
            delivery_ledger.note_send_failure(exc=e)
            logger.error("Telegram send error: %s", type(e).__name__)
            return False

    def _topic_args(self, cid) -> dict:
        scope = _TOPIC_REPLY.get()
        if scope is not None and scope.answers(self, cid) and scope.message_thread_id is not None:
            return {"message_thread_id": scope.message_thread_id}
        return {}

    @contextlib.contextmanager
    def _in_topic(self, cid, topic: int):
        """What is sent to *cid* in here goes to its *topic*."""
        scope = _TurnScope(self, cid, topic)
        token = _TOPIC_REPLY.set(scope)
        try:
            yield
        finally:
            scope.running = False
            _TOPIC_REPLY.reset(token)

    async def _send_message(self, cid, html_text: str, *, plain: str) -> int:
        """POST one message as HTML, as plain text if Telegram rejects the markup (400).
        Returns the new message id (or 0 when Telegram did not say), raises on failure."""
        resp = await self._post(
            f"{self.api_base}/sendMessage",
            json={"chat_id": cid, "text": html_text, "parse_mode": "HTML", **self._topic_args(cid)},
        )
        if resp.status_code == 400 and not _topic_is_gone(resp):
            logger.info("Telegram rejected the markup; resending the chunk as plain text")
            resp = await self._post(
                f"{self.api_base}/sendMessage", json={"chat_id": cid, "text": plain, **self._topic_args(cid)},
            )
        resp.raise_for_status()
        message_id = _message_id_of(resp)
        if message_id <= 0:
            delivery_ledger.note_unconfirmed_ack()
        else:
            delivery_ledger.note_message_id(message_id)
        return message_id

    async def _edit_message(self, cid, message_id, html_text: str, *, plain: str) -> bool | None:
        """Edit in place; None means the result is uncertain and must not be replayed."""
        try:
            body = {"chat_id": cid, "message_id": message_id, "text": html_text, "parse_mode": "HTML"}
            resp = await self._post(f"{self.api_base}/editMessageText", json=body)
            if resp.status_code == 400:
                resp = await self._post(
                    f"{self.api_base}/editMessageText",
                    json={"chat_id": cid, "message_id": message_id, "text": plain},
                )
            resp.raise_for_status()
            try:
                body = resp.json()
            except Exception:
                body = None
            result = body.get("result") if type(body) is dict and body.get("ok") is True else None
            value = result.get("message_id") if type(result) is dict else None
            if type(value) is not int or value <= 0 or value != message_id:
                delivery_ledger.note_unconfirmed_ack()
                return None
            return True
        except Exception as e:
            delivery_ledger.note_send_failure(exc=e)
            logger.debug("Telegram edit failed: %s", type(e).__name__)
            return None if delivery_ledger.classify_send_failure(exc=e).ambiguous else False

    async def edit_message(self, chat, message_id: int, text: str) -> bool | None:
        return await self._edit_message(chat, message_id, to_telegram_html(text), plain=to_plain(text))

    async def delete_message(self, chat, message_id: int) -> SendResult:
        async def post() -> bool | SendResult:
            resp = await self._post(f"{self.api_base}/deleteMessage", json={"chat_id": chat, "message_id": message_id})
            if resp.status_code == 400:
                gone = "message to delete not found" in resp.text.lower()
                return SendResult.sent("already_gone") if gone else SendResult.refused("not_deletable")
            resp.raise_for_status()
            return True

        return await self.with_retry(post)

    def writes(self, chat, message_id: int | None, going_on: bool) -> None:
        """A reply is written in place in *message_id*, or is no longer."""
        this = {(str(chat), message_id)}
        self._writing = self._writing | this if going_on else self._writing - this

    def being_written(self, chat, message_id: int) -> bool:
        return (str(chat), message_id) in self._writing

    def answered_message(self):
        scope = _RUNNING_TURN.get()
        if scope is None or scope.channel is not self or not scope.running or type(scope.reply_to) is not int:
            return None
        return scope.chat_id, scope.reply_to

    def message_on_its_way(self) -> bool:
        scope = _RUNNING_TURN.get()
        return (scope is not None and scope.channel is self and self._lanes is not None
                and self._lanes.holds(scope.chat_id))

    def begin_stream(self, chat_id=None, **kwargs) -> Optional[TelegramDraft]:
        """A draft for a reply that will be written in place; None without a chat."""
        cid = chat_id or kwargs.get("chat_id")
        if not cid:
            return None
        return TelegramDraft(self, cid, topic=kwargs.get("message_thread_id"), receipted=kwargs.get("receipted") is True)

    async def show_progress(self, target, line: str, *, message_id: int | None = None) -> int | None:
        body = {"chat_id": target, "text": line, "link_preview_options": {"is_disabled": True}}
        try:
            if message_id is not None:
                resp = await self._post(f"{self.api_base}/editMessageText", json={**body, "message_id": message_id})
            else:
                resp = await self._post(f"{self.api_base}/sendMessage", json={
                    **body, "disable_notification": True, **self._topic_args(target)})
            return _message_id_of(resp) or (0 if resp.status_code == 429 else None)
        except Exception as exc:
            logger.debug("Telegram progress line not shown: %s", type(exc).__name__)
            return 0 if delivery_ledger.classify_send_failure(exc=exc).kind == "not_connected" else None

    async def clear_progress(self, target, message_id: int, instead: str) -> bool:
        try:
            resp = await self._post(f"{self.api_base}/deleteMessage", json={"chat_id": target, "message_id": message_id})
            if resp.status_code < 300 or "message to delete not found" in resp.text.lower():
                return True
        except Exception as exc:
            logger.debug("Telegram progress line not removed: %s", type(exc).__name__)
            return False
        return bool(await self.show_progress(target, instead, message_id=message_id))

    async def send_card(self, chat_id: int, card: dict) -> SendResult:
        """Send a decision-inbox card (text + inline keyboard) built by inbox.py."""
        from .manager import ChannelManager

        async def post() -> bool:
            try:
                resp = await self._post(f"{self.api_base}/sendMessage", json={
                    "chat_id": chat_id, **self._topic_args(chat_id), **card})
                resp.raise_for_status()
                return self._scheduled_ack(resp)
            except Exception as e:
                delivery_ledger.note_send_failure(exc=e)
                logger.error("Telegram send_card error: %s", type(e).__name__)
                return False

        # H081: a receipt, but no copy: the card itself waits in the decision inbox.
        return await ChannelManager._ledgered(self.channel_id, self, card.get("text"), {"chat_id": chat_id},
                                              None, lambda: self.with_retry(post), answer=False, card=True)

    def _owner_once_live(self, generation: str | None) -> bool:
        poller = self._poll_task
        return (self._running is True and type(generation) is str and bool(generation)
                and self._owner_once_generation == generation
                and isinstance(poller, asyncio.Task) and not poller.done()
                and not poller.cancelling())

    def _consent_denial_hook_live(self, generation: str | None, hook: Callable | None) -> bool:
        registry = getattr(self.on_consent_callback, "__self__", None)
        return (
            self._owner_once_live(generation) and registry is not None
            and hook is getattr(registry, "_denial_hook", None)
            and self.consent_denial_pending is getattr(registry, "_denial_pending_hook", None)
            and self.consent_pending is getattr(registry, "_pending_hook", None)
            and self.on_consent_stop is getattr(registry, "_stop_hook", None)
        )

    def _owner_once_denial_hook_live(self, generation: str | None,
                                      hook: Callable | None) -> bool:
        registry = getattr(self.on_owner_once_callback, "__self__", None)
        return (
            self._owner_once_live(generation) and registry is not None
            and hook is getattr(registry, "_denial_hook", None)
            and self.owner_once_denial_pending is getattr(
                registry, "_denial_pending_hook", None)
            and self.owner_once_pending is getattr(registry, "_pending_hook", None)
            and self.on_owner_once_stop is getattr(registry, "_stop_hook", None)
        )

    @staticmethod
    def _owner_once_parts(text: str) -> tuple[str, ...] | None:
        """Split plain text at Telegram's 4096 UTF-16-unit message boundary."""
        if type(text) is not str or not text:
            return None
        parts: list[str] = []
        current: list[str] = []
        units = total = 0
        for char in text:
            code = ord(char)
            if 0xD800 <= code <= 0xDFFF:
                return None
            size = 2 if code > 0xFFFF else 1
            total += size
            if total > 24_576:
                return None
            if units + size > TELEGRAM_MAX_MESSAGE_LENGTH:
                parts.append("".join(current))
                current = []
                units = 0
            current.append(char)
            units += size
        if current:
            parts.append("".join(current))
        return tuple(parts)

    async def send_pending_card(self, text: str, *, reply_markup: dict, chat_id: int,
                                message_thread_id: int | None = None) -> int | None:
        """Plain prompt parts with buttons only on the exact final receipt."""
        generation = self._pending_callback_generation
        parts = self._owner_once_parts(sanitize_outbound(text))
        if (not self._running or generation is None or self.client.is_closed
                or type(chat_id) is not int or chat_id == 0 or parts is None
                or type(reply_markup) is not dict
                or (message_thread_id is not None
                    and (type(message_thread_id) is not int or message_thread_id <= 0))):
            delivery_ledger.note_send_failure()
            return None
        for index, part in enumerate(parts):
            if not self._running or generation is not self._pending_callback_generation:
                delivery_ledger.note_send_failure()
                return None
            body = {"chat_id": chat_id, "text": part, "disable_web_page_preview": True}
            if message_thread_id is not None:
                body["message_thread_id"] = message_thread_id
            if index == len(parts) - 1:
                body["reply_markup"] = reply_markup
            try:
                response = await self._post(f"{self.api_base}/sendMessage", json=body)
            except Exception as exc:
                if isinstance(exc, httpx.HTTPStatusError):
                    delivery_ledger.note_send_failure(status=exc.response.status_code)
                elif isinstance(exc, (httpx.RequestError, TimeoutError)):
                    delivery_ledger.note_send_failure(exc=exc)
                else:
                    # An unexpected transport failure supplies no proof of refusal.
                    delivery_ledger.note_unconfirmed_ack()
                logger.warning("Pending prompt delivery failed")
                return None
            if not response.is_success:
                try:
                    error_body = response.json()
                    description = error_body.get("description", "") if type(error_body) is dict else ""
                except (ValueError, TypeError):
                    description = ""
                delivery_ledger.note_send_failure(
                    status=response.status_code,
                    description=description if type(description) is str else "",
                )
                return None
            message_id = _message_id_of(response)
            if message_id <= 0:
                delivery_ledger.note_unconfirmed_ack()
                return None
            delivery_ledger.note_message_id(message_id)
            # A later part or lifecycle fence can fail after this part was accepted.
            # A fully acknowledged send is still recorded as sent by finished(True).
            delivery_ledger.note_partial()
            if not self._running or generation is not self._pending_callback_generation:
                delivery_ledger.note_send_failure()
                return None
        return message_id

    async def edit_pending_card(self, chat_id: int, message_id: int, text: str, reply_markup: dict) -> bool:
        """Change a card this bot sent (H106): its words and its buttons, or without *text* the
        buttons alone. True when the message is then as asked, also when it was before."""
        parts = self._owner_once_parts(sanitize_outbound(text)) if text else ()
        if parts is None or len(parts) > 1 or not self._running or self.client.is_closed:
            return False
        body = {"chat_id": chat_id, "message_id": message_id, "reply_markup": reply_markup}
        if parts:
            body.update(text=parts[0], link_preview_options={"is_disabled": True})
        method = "editMessageText" if parts else "editMessageReplyMarkup"
        try:
            response = await self._post(f"{self.api_base}/{method}", json=body)
            if response.status_code == 400 and "message is not modified" in response.text.lower():
                return True
            response.raise_for_status()
            return response.json().get("ok") is True
        except Exception as exc:
            logger.warning("Telegram card could not be updated: %s", type(exc).__name__)
            return False

    async def _handle_pending_callback(self, callback, generation, hook):
        """Owned fast ingress: no chat lease, batching, or model fallback."""
        if (not self._running or self.client.is_closed
                or generation is not self._pending_callback_generation):
            return
        try:
            result = await hook(callback)
            applied = getattr(result, "applied", False) is True
            if (not self._running or self.client.is_closed
                    or generation is not self._pending_callback_generation):
                return
            if applied and getattr(result, "shown", False) is not True:
                message = callback["message"]
                markup = getattr(result, "markup", None) or {"inline_keyboard": []}
                try:
                    response = await self._post(f"{self.api_base}/editMessageReplyMarkup", json={
                        "chat_id": message["chat"]["id"], "message_id": message["message_id"],
                        "reply_markup": markup,
                    })
                    response.raise_for_status()
                    if response.json().get("ok") is not True:
                        logger.warning("Pending prompt buttons could not be updated")
                except Exception:
                    # Revision has advanced. Old buttons cannot mutate the prompt;
                    # the original text-reply fallback remains available.
                    logger.warning("Pending prompt buttons could not be updated")
            notice = getattr(result, "notice", "")[:200] or (
                      "Type your answer in this chat." if applied
                      and getattr(result, "status", None) == "awaiting_text"
                      else "Applied." if applied else "Not applied.")
            await self._answer_callback(callback["id"], notice)
        except Exception:
            logger.warning("Pending callback not applied")
            if self._running and not self.client.is_closed:
                await self._answer_callback(callback["id"], "Not applied.")

    async def send_owner_once_card(self, chat_id: int, card: dict) -> int | None:
        """Send every plain-text part; bind buttons only to the final receipt."""
        generation = self._owner_once_generation
        if (not self._owner_once_live(generation) or type(chat_id) is not int
                or chat_id == 0 or not isinstance(card, dict)):
            return None
        parts = self._owner_once_parts(sanitize_outbound(card.get("text")))
        markup = card.get("reply_markup")
        if parts is None or (markup is not None and type(markup) is not dict):
            return None
        message_id = 0

        async def post(body: dict) -> bool:
            nonlocal message_id
            if not self._owner_once_live(generation):
                return False
            response = await self._post(f"{self.api_base}/sendMessage", json=body)
            response.raise_for_status()
            message_id = _message_id_of(response)
            return self._acknowledged(response)

        for number, part in enumerate(parts):
            body = {"chat_id": chat_id, "text": part}
            if number == len(parts) - 1 and markup is not None:
                body["reply_markup"] = markup
            if not await self.with_retry(functools.partial(post, body)):
                logger.warning("Owner-once card delivery failed")
                return None
            if not self._owner_once_live(generation):
                return None
        return message_id

    async def send_consent_card(self, chat_id: int, card: dict) -> int | None:
        """Return the verified final Bot API message ID for a reusable card."""
        return await self.send_owner_once_card(chat_id, card)

    async def request_decision_reason(self, task_id: int, *, chat_id: int) -> int:
        """Offer an optional reply bound to one rejected decision, not a chat turn."""
        posting = self._reason_prompts_posting
        posting[chat_id] = posting.get(chat_id, 0) + 1
        try:
            response = await self._post(f"{self.api_base}/sendMessage", json={
                "chat_id": chat_id,
                "text": f"Task #{task_id} rejected. Reply to this message within 2 minutes with an optional reason (maximum 280 characters).",
                "reply_markup": {"force_reply": True, "selective": True},
            })
            response.raise_for_status()
            return _message_id_of(response)
        finally:
            # The caller registers the returned id before it next awaits, so from the
            # poll loop's point of view the prompt is either on its way or registered.
            left = posting.pop(chat_id, 1) - 1
            if left > 0:
                posting[chat_id] = left

    async def _answer_callback(self, callback_id: str, text: str = ""):
        try:
            await self._post(
                f"{self.api_base}/answerCallbackQuery",
                json={"callback_query_id": callback_id, "text": text},
            )
        except Exception as e:
            logger.debug("Telegram answerCallbackQuery failed (cosmetic): %s", e)

    async def send_action(self, chat_id: int, action: str = "typing"):
        try:
            await self._post_sign(chat_id, "sendChatAction", {"action": action, **self._topic_args(chat_id)})
        except Exception as e:
            logger.debug("Telegram sendChatAction failed (cosmetic): %s", type(e).__name__)

    async def _post_sign(self, chat_id, method: str, body: dict):
        """A call that only shows something. After a 429 the chat gets none for as long as Telegram
        asked, so that the signs do not use up what the answer needs: None, and nothing was sent."""
        now = time.monotonic()
        if now < self._signs_rest.get(chat_id, 0.0):
            return None
        self._signs_rest.pop(chat_id, None)
        resp = await self._post(f"{self.api_base}/{method}", json={"chat_id": chat_id, **body})
        if resp.status_code == 429:
            self._signs_rest[chat_id] = now + (self._flood_wait(resp) or SIGNS_REST_S)
        return resp

    def turn_sign_target(self, options: dict):
        """The message this turn answers, when ``channels.turn_reactions`` wants a sign on it and
        Nerva answers its sender (as for the typing sign)."""
        scope = _RUNNING_TURN.get()
        if scope is None or not scope.answers(self, options.get("chat_id")):
            return None
        return self._sign_target(options, scope.message_id)

    def _sign_target(self, options: dict, message_id):
        try:
            where = get_value("channels", "turn_reactions", "private")
        except Exception:
            return None                         # a sign never stops a turn
        in_room = options.get("chat_type", "private") != "private"
        chat_id = self.typing_target(options)
        if (chat_id is None or type(message_id) is not int
                or where not in ("private", "everywhere") or (in_room and where != "everywhere")):
            return None
        return chat_id, message_id

    def _sign_while_waiting(self, chat_id, uid, written_at, session_meta: dict):
        """H683 — the sign of a message whose turn cannot begin yet: another answer is being written
        in its chat. None when it can, or when its turn would carry no sign."""
        if self._lanes is None or not self._lanes.holds(chat_id):
            return None
        with inbound_policy.written(written_at):
            target = self._sign_target({**session_meta, "chat_id": chat_id, "sender": uid},
                                       session_meta.get("_message_id"))
        return None if target is None else turn_sign.TurnSign(self, target, after=base.TYPING_AFTER_S)

    async def show_turn_sign(self, chat, message_id: int, state) -> bool:
        reaction = [{"type": "emoji", "emoji": TURN_SIGNS[state]}] if state is not None else []
        try:
            resp = await self._post_sign(chat, "setMessageReaction", {"message_id": message_id, "reaction": reaction})
        except Exception as exc:
            logger.debug("Telegram reaction not set: %s", type(exc).__name__)
            return False                        # setting the same reaction again changes nothing
        # A refusal (reactions are off in this chat, the message is gone) stays one.
        return resp is not None and resp.status_code != 429 and resp.status_code < 500

    def typing_target(self, options: dict):
        """The chat of a turn whose sender Nerva answers. A message that is only observed and a
        sender who would be held get no sign: it would say that Nerva reads them."""
        chat_id = options.get("chat_id")
        if type(chat_id) is not int or options.get("observe_only"):
            return None
        try:
            allowed = self.may_receive(chat_id, options.get("sender"), options.get("message_thread_id"), hours=True)
        except Exception:
            return None
        return chat_id if allowed is True else None

    async def _show_typing(self, target) -> None:
        await self.send_action(target, "typing")

    async def _poll_loop(self):
        # H677: while the poll loop runs, each chat's turns go to that chat's lane, so
        # one slow answer never holds another chat's messages.
        # A loop that began again after it had ended goes on with the lanes it left behind.
        if self._lanes is None:
            self._lanes = ChatLanes(name="telegram")
        while self._running:
            cut_short: Optional[_Page] = None
            polled = False
            lease = None
            try:
                # H117: while pieces of a burst are held, poll without the long wait so
                # the batch flushes when its window closes, not 25 s later.
                # H116: while catching up after a start, poll without the long wait too,
                # so the catch-up ends (an empty page) before any live update is read.
                wait = self._batch.wait()
                if not self._catching_up and wait is not None and wait > 0:
                    while self._running and not self._catching_up:
                        remaining = self._batch.wait()
                        if remaining is None or remaining <= 0:
                            break
                        await asyncio.sleep(remaining)
                lease, gate_wait = self._poll_circuit.admit()
                if lease is None:
                    await _backoff_sleep(gate_wait)
                    continue
                if self._catching_up or wait is not None:
                    updates = await self._get_updates(timeout=0)
                else:
                    updates = await self._get_updates()
                polled = True
                self._poll_circuit.success(lease)
                lease = None
                self._poll_succeeded()
                # H117: when this page came back, read once, before any update in it is
                # handled; a claimed reply in it is stamped from this reading.
                page = cut_short = self._page_received()
                await self._identify()
                if self._catching_up:
                    # H116: read the whole backlog first (each update is taken and its
                    # offset saved), then hand over what the bounds admit, newest kept.
                    # Updates come in order: a live one ends the backlog.
                    live = False
                    for up in self._taken_before() if self._look_back else ():
                        await self._hold_backlog(up, before=True)
                    for up in updates:
                        self._take(up)
                        live = await self._hold_backlog(up) or live
                    if not updates or live:
                        self._catching_up = False
                        await self._hand_over_backlog(page)
                else:
                    for up in updates:
                        # H116: saved before the update is handled, so a crash never handles
                        # it twice after the restart (a turn runs at most once).
                        self._take(up)
                        await self._handle_taken(up, page)
                cut_short = None
                for key in self._batch.due():
                    await self._flush_turn(key)
            except asyncio.CancelledError:
                if lease is not None:
                    self._poll_circuit.release(lease)
                raise
            except Exception as e:
                if not polled:
                    # H100: the Bot API did not answer; classify and climb the shared ladder.
                    try:
                        await self._poll_failed(e, lease=lease)
                    finally:
                        if lease is not None:
                            self._poll_circuit.release(lease)
                    continue
                logger.warning("Telegram update handling error: %s", type(e).__name__)
                if cut_short is not None:
                    # Handling this page raised before every update in it was handled. The
                    # updates after the failing one come again on the next page; this page
                    # already carried them, so it is no lower bound for them: the next page's
                    # previous page stays the one before this. With none before it (the first
                    # page, or one whose reading failed) this page's own instant is still a true
                    # lower bound for what comes again, and it is kept.
                    self._last_page_at = (cut_short.previous if cut_short.previous is not None
                                          else cut_short.now)
                # Nothing can join a held batch during the pause: what is held goes out now
                # rather than when a poll next succeeds.
                await self._flush_all_turns()
                await asyncio.sleep(HANDLING_ERROR_PAUSE)
        # Stopping never drops what a sender already said: held pieces go out now, and
        # the turns already in their chats' lanes get a bounded time to finish.
        await self._flush_all_turns()
        await self.close_lanes(LANE_DRAIN_BUDGET)

    async def _hand_over_backlog(self, page) -> None:
        """H116 — the messages a catch-up kept, oldest first. One that cannot be handled is counted
        and never tried again, and the next one goes on."""
        held, self._held = list(self._held), []
        for number, up in enumerate(held):
            try:
                await self._handle_taken(up, page, fresh=False)
            except asyncio.CancelledError:
                self._held_before = tuple(held[number + 1:])
                raise
            except Exception as exc:
                logger.warning("Telegram: a message of the backlog could not be handled (%s)", type(exc).__name__)
                if self._backfill is not None:
                    self._backfill.failed += 1
        if self._backfill is not None:
            self.health.backfill = self._backfill.counts()

    def _ladder(self) -> Backoff:
        backoff = self.__dict__.get("_backoff")
        if backoff is None:
            backoff = self._backoff = Backoff()
        return backoff

    @property
    def bot_username(self) -> Optional[str]:
        """The bot's @name as Telegram gave it; None until the channel has connected."""
        return self._bot_username

    @property
    def answers_inline(self) -> Optional[bool]:
        """H682: whether the bot's inline mode is on, as Telegram said when it connected."""
        return self._answers_inline

    def health_snapshot(self) -> dict:
        row = super().health_snapshot()
        row["circuit"] = self._poll_circuit.snapshot()
        return row

    def _poll_succeeded(self) -> None:
        self._ladder().success()
        self.health.ok()
        if self._catching_up and self._cutoff is None:
            # H116: the backlog is what was dated before the channel was reading again.
            self._cutoff = self._telegram_now()
        if self._backfill is not None:
            self.health.backfill = self._backfill.counts()

    def _enter_catch_up(self) -> None:
        """H116 — the next pages are a backlog (after a start, or an outage while running):
        bounded, commands and taps refused. Only for a channel run by start()."""
        if self._started_wall is None:
            return
        self._catching_up = True
        self._cutoff = None
        # What an unfinished catch-up holds is judged again: by now it may be older than allowed.
        self._look_back = True
        self._held_before, self._held = (*self._held_before, *self._held), []
        self._backfill = BackfillBudget()
        self.health.backfill = self._backfill.counts()

    def _telegram_now(self) -> float:
        """The time by the clock Telegram dates messages with, as far as it has said."""
        return time.time() + self._clock_ahead

    def _note_telegram_clock(self, resp) -> None:
        """H116 — a host whose clock is behind would take what was sent just before the start for
        live, and run a command in it."""
        try:
            said = parsedate_to_datetime(resp.headers["date"]).timestamp()
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
            return
        if plausible_date(said):
            self._clock_ahead = said - time.time()

    async def _poll_failed(self, exc: Exception, *, lease=None) -> None:
        """H100 — one failed getUpdates. A fatal answer (the token is wrong or revoked) is
        shown on the status surface, the owner is told on another channel, and the channel
        looks again only every ``FATAL_REPROBE_S`` (so a fixed token heals by itself);
        anything else waits the next rung of the ladder (or the server's retry_after).
        Logged by kind only: the request URL holds the bot token."""
        failure = transport.classify(exc, via=self._via)
        # Nothing can join a held batch while the API is unreachable: send it now.
        await self._flush_all_turns()
        # H116: what queues up during the outage is a backlog too.
        self._enter_catch_up()
        if failure.fatal:
            if lease is not None:
                self._poll_circuit.release(lease)
            self.health.failed_fatally(failure.kind, reprobe_in=FATAL_REPROBE_S)
            self.line.lost(failure.kind, FATAL_REPROBE_S)
            # FP: logs the failure kind and the env-var name only; the token itself is never logged.
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            logger.error("Telegram channel stopped: the Bot API refused the bot token (%s). "
                         "Fix TELEGRAM_BOT_TOKEN; Nerva looks again every %.0f min.",
                         failure.kind, FATAL_REPROBE_S / 60)
            await _backoff_sleep(FATAL_REPROBE_S)
            return
        delay = self._ladder().failure()
        if failure.retry_after is not None:
            delay = max(delay, failure.retry_after)
        if lease is not None:
            delay = max(delay, self._poll_circuit.failure(
                lease, retry_after=failure.retry_after or 0))
        self.health.retrying(failure.kind, delay)
        self.line.lost(failure.kind, delay)
        logger.warning("Telegram poll failed (%s); retrying in %.0f s", failure.kind, delay)
        await _backoff_sleep(delay)

    def _answers_sender(self, uid) -> bool:
        """Whether Nerva already answers this sender (paired or allowlisted): only they are
        told a backfilled command was not run; anyone else hears nothing. An owner id list
        that is set shuts out everyone it does not name, paired or not."""
        if self.allowed_users:
            return uid in self.allowed_users
        pairing = getattr(self, "_pairing", None)
        try:
            return bool(pairing is not None and pairing.is_allowed("telegram", str(uid)))
        except Exception:
            return False

    def may_receive(self, chat_id, sender, topic=None, *, hours: bool = False) -> bool:
        """H081 — whether a reply that waited may still go to this chat: the person it answers
        passes the gates of a new message now (allowlist, pairing, and the place's own rules).
        *hours*: and the message being answered was written while the place is open."""
        chat = int(chat_id)
        person = sender if sender not in (None, "") else chat if chat > 0 else None
        if person is None:
            return False
        if self.allowed_users and int(person) not in self.allowed_users:
            return False
        if self._pairing is not None and self._pairing.is_allowed("telegram", str(person)) is not True:
            return False
        return self.inbound.judge(
            "telegram", "", chat_type="private" if chat > 0 else "supergroup", chat_id=chat, topic=topic,
            sender=person, base=self.group_policy, addressed=True, hours=hours).action == ANSWER

    def _held_sender(self, uid) -> bool:
        """H059 — a sender the gateway will hold: the pairing store does not admit them.

        Nothing of theirs is fetched and nothing is said here; the message goes to the
        gateway, whose one ladder decides between a pairing request, a notice and silence.
        Without a store this adapter cannot tell, and says no.
        """
        if self.allowed_users and uid in self.allowed_users:
            return False
        pairing = getattr(self, "_pairing", None)
        if pairing is None:
            return False
        try:
            return pairing.is_allowed("telegram", str(uid)) is not True
        except Exception:
            return True

    def _gate(self, msg: dict, uid, text: str, *, hours: bool = False) -> GateDecision:
        """The owner's rules for *msg*, judged on *text* (its words or its caption). Without
        *hours* the time it was written does not count: see ``InboundPolicy.judge``."""
        chat = msg.get("chat") or {}
        return self.inbound.judge(
            "telegram", text,
            base=self.group_policy,
            chat_type=chat.get("type", "private"),
            chat_id=chat.get("id"),
            topic=topic_id(msg),
            sender=uid,
            hours=hours,
            at=_written_at(msg),
            entities=msg.get("entities") or msg.get("caption_entities") or (),
            reply_to_from_id=(
                ((msg.get("reply_to_message") or {}).get("from") or {}).get("id")
            ),
            bot_id=self._bot_id,
            bot_username=self._bot_username,
        )

    async def _take_late(self, up, page=None) -> bool:
        """H120 — a new message that reaches the running poll long after it was sent (a
        stuck queue on Telegram's side). A command in it is refused, never run, and a
        sender the owner actually paired or allowlisted gets one short notice (nobody else
        is told anything). Any other message is handled, marked as a backfill so it never
        answers a pending prompt; the backfill window does not drop it. True when it was
        dealt with here. Edits, taps and every other update keep the live path."""
        msg = up.get("message") if isinstance(up, dict) else None
        if not isinstance(msg, dict):
            return False
        date = msg.get("date")
        try:
            now = self._wall_clock()
        except Exception:
            return False   # no readable clock: nothing can be judged late
        if not delivered_late(date, now):
            return False
        self.late_deliveries = getattr(self, "late_deliveries", 0) + 1
        text = msg.get("text") if isinstance(msg.get("text"), str) else msg.get("caption")
        if looks_like_command(text):
            sender = (msg.get("from") or {}).get("id")
            chat_id = (msg.get("chat") or {}).get("id")
            if (type(chat_id) is int and self._explicitly_known(sender)
                    and self._gate(msg, sender, text).action == ANSWER):
                await self.send(LATE_COMMAND_REFUSED, chat_id=chat_id, voice=False, plain=True,
                                message_thread_id=topic_id(msg))
            return True
        await self._handle_update({**up, "message": {**msg, "_backfilled": True, "_late": True}}, page)
        return True

    async def _refused_as_stale(self, msg, uid, chat_id, text) -> bool:
        """H116 — an old message whose turn would be an order (:func:`~.backfill.stale_order`) is
        refused here, where the words are what the turn would be, and its sender is told."""
        if msg.get("_backfilled") is not True:
            return False
        direct = (msg.get("chat") or {}).get("type", "private") == "private"
        if not stale_order(text, direct=direct, resets=self.is_reset_text):
            return False
        # Of a voice note: no answer will speak for it.
        topic = topic_id(msg)
        self._voice_pending.discard((chat_id, str(uid)) if topic is None else (chat_id, str(uid), topic))
        late = msg.get("_late") is True
        if self._backfill is not None and not late:
            self._backfill.refused_commands += 1
            self._backfill.processed = max(0, self._backfill.processed - 1)
            self.health.backfill = self._backfill.counts()
        if self._explicitly_known(uid) if late else self._answers_sender(uid):
            await self.send(LATE_COMMAND_REFUSED if late else COMMAND_REFUSED, chat_id=chat_id, voice=False, plain=True)
        return True

    def _explicitly_known(self, uid) -> bool:
        """A sender the owner allowlisted or paired, not merely one the gate lets through
        because pairing is switched off: only they are told a late command was refused."""
        if self.allowed_users:
            return uid in self.allowed_users
        pairing = getattr(self, "_pairing", None)
        try:
            from .pairing import ALLOWED, sender_allowlisted

            return bool(pairing is not None and (
                sender_allowlisted("telegram", str(uid))
                or pairing.status("telegram", str(uid)) == ALLOWED))
        except Exception:
            return False

    async def _hold_backlog(self, up, *, before: bool = False) -> bool:
        """H116 — :meth:`_hold_one`; what it did not hold is done with."""
        offered = {up.get("update_id"), *(held.get("update_id") for held in self._held)}
        live = await self._hold_one(up, before=before)
        self._begun(offered - {held.get("update_id") for held in self._held})
        return live

    async def _hold_one(self, up, *, before: bool) -> bool:
        """H116 — one update read while catching up. A queued tap is answered "not
        applied"; a message dated before the cutoff is a backfill: too old is skipped, a
        command is refused (never dispatched), the rest is held and marked so it takes the
        live path but never answers a pending prompt. Later updates are held as they are.
        At most the budget's newest backfilled messages are kept. *before*: it was taken before
        this catch-up, so it is a backfill whatever its date. True for a live update."""
        budget = self._backfill if self._backfill is not None else BackfillBudget()
        cb = up.get("callback_query") if isinstance(up, dict) else None
        if cb is not None:
            budget.refused_taps += 1
            callback_id = cb.get("id") if isinstance(cb, dict) else None
            if type(callback_id) is str and 0 < len(callback_id) <= 128:
                await self._answer_callback(callback_id, TAP_REFUSED)
            self.health.backfill = budget.counts()
            return False
        if isinstance(up, dict) and "inline_query" in up:
            return False        # H682: whoever typed it has stopped looking at the list
        if isinstance(up, dict) and "message_reaction" in up:
            sent = up["message_reaction"].get("date") if isinstance(up["message_reaction"], dict) else None
            if before or is_backlog(sent, self._cutoff if self._cutoff is not None else self._telegram_now()):
                return False    # H080: a watcher is told of what happens, not of what did while the hub was off
            self._held.append(up)
            return True
        msg = _update_message(up)
        date = msg.get("date") if isinstance(msg, dict) else None
        if not before and not is_backlog(date, self._cutoff if self._cutoff is not None else self._telegram_now()):
            self._held.append(up)
            return True
        if not budget.fresh(date, self._telegram_now()):
            self.health.backfill = budget.counts()
            return False
        text = msg.get("text") if isinstance(msg.get("text"), str) else msg.get("caption")
        if looks_like_command(text):
            budget.refused_commands += 1
            self.health.backfill = budget.counts()
            sender = (msg.get("from") or {}).get("id")
            chat_id = (msg.get("chat") or {}).get("id")
            if (type(chat_id) is int and self._answers_sender(sender)
                    and self._gate(msg, sender, text).action == ANSWER):
                await self.send(COMMAND_REFUSED, chat_id=chat_id, voice=False, plain=True,
                                message_thread_id=topic_id(msg))
            return False
        key = next(k for k in _MESSAGE_KEYS if up.get(k) is msg)
        self._held.append({**up, key: {**msg, "_backfilled": True}})
        backfilled = [i for i, held in enumerate(self._held) if (_update_message(held) or {}).get("_backfilled")]
        if len(backfilled) > budget.limit:
            # Over budget: the oldest backfilled message goes.
            self._held.pop(backfilled[0])
            budget.skipped_over_budget += 1
        budget.processed = min(len(backfilled), budget.limit)
        self.health.backfill = budget.counts()
        return False

    def _heal_dead_target(self, up) -> None:
        """H081 — a chat that writes to the bot is reachable again: lift its dead flag so
        the next reply is tried. Cheap when nothing is flagged (an in-memory check)."""
        msg = _update_message(up)
        chat = msg.get("chat") if isinstance(msg, dict) else None
        chat_id = chat.get("id") if isinstance(chat, dict) else None
        if type(chat_id) is not int:
            return
        store = delivery_ledger.store() if self._cursor_store is None else self._cursor_store
        try:
            if store is not None and store.is_dead("telegram", chat_id):
                store.clear_dead("telegram", chat_id)
        except Exception:
            logger.debug("Telegram dead-target heal skipped", exc_info=True)

    def _take_reaction(self, reaction: object) -> None:
        """H080: tell of an emoji put on a message, or taken away, by a person Nerva answers in a chat
        it listens to. Of anybody else, a bot, or someone who reacts as a channel, nothing is told."""
        if not isinstance(reaction, dict):
            return
        user, chat, message = reaction.get("user"), reaction.get("chat"), reaction.get("message_id")
        if (not isinstance(user, dict) or user.get("is_bot") is not False or type(user.get("id")) is not int
                or not isinstance(chat, dict) or type(chat.get("id")) is not int or type(message) is not int):
            return
        uid, in_room = user["id"], chat.get("type") != "private"
        if (self.allowed_users and uid not in self.allowed_users) or self._held_sender(uid):
            return
        rule = self.inbound.judge("telegram", "", base=self.group_policy, chat_type=chat.get("type") or "unknown",
                                  chat_id=chat["id"], sender=uid, addressed=True, hours=False)
        if rule.action == DROP:
            return
        reactions.changed("telegram", chat=chat["id"], message=message, sender=uid, in_room=in_room,
                          before=reactions.telegram_names(reaction.get("old_reaction")),
                          after=reactions.telegram_names(reaction.get("new_reaction")))

    async def _handle_update(self, up: dict, page: Optional[_Page] = None) -> None:
        """One update: a button tap, an ignored message, a rejection's reason (H487), or a
        turn piece to batch (H117). *page* is when the update's getUpdates page came back
        (see ``_reason_arrival``); None for an update handled outside the poll loop."""
        self.line.took(up)
        self._heal_dead_target(up)
        if "inline_query" in up:
            self._take_inline_query(up["inline_query"])
            return
        if "message_reaction" in up:
            self._take_reaction(up["message_reaction"])
            return
        # Decision-inbox button taps arrive as callback_query updates.
        cb = up.get("callback_query")
        if cb:
            from ..autonomy.inbox import shown_first

            data = shown_first(cb.get("data"))
            cb = {**cb, "data": data, "message": _in_real_topic(cb.get("message"))}
            if type(data) is str and data.startswith(("h067:", PICKER_PREFIX)):
                callback_id = cb.get("id")
                hook = self.pending_callback_handler
                if (self._running and not self.client.is_closed and callable(hook)
                        and type(callback_id) is str and 0 < len(callback_id) <= 128
                        and callback_id not in self._pending_callback_fast
                        and len(self._pending_callback_fast) < 32):
                    task = asyncio.create_task(self._handle_pending_callback(
                        cb, self._pending_callback_generation, hook), name="telegram-pending-callback")
                    self._pending_callback_fast[callback_id] = task
                    task.add_done_callback(
                        lambda done, key=callback_id: self._pending_callback_fast.get(key) is done
                        and self._pending_callback_fast.pop(key, None))
                elif self._running and not self.client.is_closed:
                    await self._answer_callback(callback_id or "", "Not applied.")
                return
            if type(data) is str and data.startswith("apc:"):
                # The turn that asked may hold this chat's lane: never wait behind it.
                if self._running and data not in self._card_fast and len(self._card_fast) < 32:
                    task = asyncio.create_task(self._handle_card_callback(cb), name="telegram-tool-card")
                    self._card_fast[data] = task
                    task.add_done_callback(
                        lambda done, key=data: self._card_fast.get(key) is done
                        and self._card_fast.pop(key, None))
                else:
                    await self._answer_callback(cb.get("id") or "", "Not applied.")
                return
            from ..autonomy.inbox import parse_consent_callback_data

            data = cb.get("data")
            parsed_consent = parse_consent_callback_data(data)
            if parsed_consent is not None or (type(data) is str and data.startswith("autc:")):
                if parsed_consent is None:
                    await self._answer_callback(cb.get("id", ""), "Not applied.")
                    return
                nonce, choice = parsed_consent
                generation = self._owner_once_generation
                callback_hook = self.on_consent_callback
                pending_hook = self.consent_pending
                reserved = False
                if (self._owner_once_live(generation) and callback_hook is not None
                        and pending_hook is not None and nonce not in self._consent_fast
                        and len(self._consent_fast) < 32):
                    try:
                        reserved = pending_hook(cb) is True
                    except Exception:
                        reserved = False
                if reserved:
                    task = asyncio.create_task(self._handle_consent_callback(
                        cb, nonce, choice, generation, callback_hook, pending_hook,
                    ))
                    self._consent_fast[nonce] = task
                    task.add_done_callback(
                        lambda done, key=nonce: self._consent_fast.get(key) is done
                        and self._consent_fast.pop(key, None)
                    )
                else:
                    await self._answer_callback(cb.get("id", ""), "Not applied.")
                return
            await self._flush_all_turns()      # what was said before the tap goes first
            chat = ((cb.get("message") or {}).get("chat") or {}).get("id")
            from ..autonomy.inbox import parse_owner_once_callback_data
            parsed_once = parse_owner_once_callback_data(cb.get("data"))
            generation = self._owner_once_generation
            if (parsed_once is not None and self._owner_once_live(generation)
                    and self.owner_once_pending is not None
                    and self.on_owner_once_callback is not None
                    and parsed_once[0] not in self._owner_once_fast
                    and len(self._owner_once_fast) < 32):
                try:
                    reserved = self.owner_once_pending(cb) is True
                except Exception:
                    reserved = False
                if reserved:
                    nonce, choice = parsed_once
                    callback_hook = self.on_owner_once_callback
                    pending_hook = self.owner_once_pending
                    task = asyncio.create_task(self._handle_owner_once_callback(
                        cb, nonce, choice, generation, callback_hook, pending_hook,
                    ))
                    self._owner_once_fast[nonce] = task
                    task.add_done_callback(
                        lambda done, key=nonce: self._owner_once_fast.get(key) is done
                        and self._owner_once_fast.pop(key, None)
                    )
                    return
            await self._in_chat(chat, lambda: self._handle_callback(cb))
            return
        msg = _in_real_topic(up.get("message") or up.get("edited_message"))
        if not msg:
            return
        msg = {**msg, "_update_id": up.get("update_id")}      # H081: what the keys of its replies are made of
        msg.pop("_command_seed", None)
        if (up.get("message") is None or any(msg.get(field) for field in (
                "forward_origin", "forward_from", "forward_from_chat", "forward_sender_name"))):
            # This narrowing marker also follows the ordinary queued path; otherwise
            # a forwarded/edited reply could be intercepted later by the gateway.
            msg = {**msg, "_pending_input_ineligible": True}
        # H116: a backfilled message takes the live path but never answers a pending
        # question or a decision-reason prompt (one may have been raised after the restart).
        backfilled = msg.get("_backfilled") is True
        if backfilled:
            msg = {**msg, "_pending_input_ineligible": True}
        uid = msg["from"]["id"]
        if self.allowed_users and uid not in self.allowed_users:
            logger.info("Ignored message from user %s", log_safe(uid))
            return
        text = msg.get("text", "")
        chat_id = msg["chat"]["id"]
        private_restart_phrase = (msg["chat"].get("type") == "private"
                                  and plaintext_restart(text))
        # A photo, a voice note or a captioned image used to land
        # here and be dropped by `if not text`, with no reply and
        # nothing the sender could learn from. Recognise it first;
        # a text-only message is unaffected (classify returns None).
        attachment = classify(msg)
        if not text and attachment is None:
            return
        if up.get("message") is None and attachment is not None and attachment.kind == KIND_LOCATION:
            return      # a live location moved: an edit every few seconds, not a new message
        seed = self._restart_command_seed(up, msg, text, attachment)
        if seed is not None:
            msg["_command_seed"] = seed
        # A `/start <token>` deeplink pairs this sender and stops here:
        # the payload is a credential, so it must never be forwarded to
        # the orchestrator, echoed, or logged as message text.
        if await self._maybe_pair_deeplink(
                text, uid, chat_id, in_room=msg["chat"].get("type", "private") != "private"):
            return
        # A native denial is a direct reply to one delivered card. Dispatch it
        # outside the chat lane: that lane may contain the very tool turn waiting for it.
        # Consume every exact /deny command, including stale or malformed attempts, so
        # an old card reply cannot become a model turn. H059: a /deny the room rules leave
        # unanswered, or from a sender the gateway holds, takes the ordinary path, which
        # ends in that silence or that hold instead of an acknowledgement.
        # H065: ``/deny <id> …`` that answers no message names its requests itself; it is the
        # owner command, judged and answered by the command plane (never a model turn either).
        named = (type(text) is str and text.startswith("/deny") and text[5:6].isspace()
                 and up.get("message") is not None and attachment is None
                 and not backfilled and "reply_to_message" not in msg
                 and not msg.get("_pending_input_ineligible")
                 and names_requests(text[5:]))
        if (type(text) is str and text.startswith("/deny") and not named
                and (len(text) == 5 or text[5].isspace())
                and not self._held_sender(uid)
                and self._gate(msg, uid, text).action == ANSWER):
            reply_id = (msg.get("reply_to_message") or {}).get("message_id")
            message_id = msg.get("message_id")
            generation = self._owner_once_generation
            key = (chat_id, message_id)
            if (up.get("message") is None or attachment is not None
                    or any(msg.get(field) for field in (
                        "forward_origin", "forward_from", "forward_from_chat",
                        "forward_sender_name",
                    ))
                    or type(chat_id) is not int or type(uid) is not int
                    or type(message_id) is not int or message_id <= 0
                    or type(reply_id) is not int or reply_id <= 0
                    or not self._owner_once_live(generation)):
                await self._consent_denial_ack(chat_id, "Not applied.")
                return
            consent_hook = self.on_consent_denial_reply
            owner_hook = self.on_owner_once_denial_reply
            try:
                consent = (self._consent_denial_hook_live(generation, consent_hook)
                           and self.consent_denial_pending(
                               chat_id=chat_id, user_id=uid,
                               reply_to_message_id=reply_id,
                           ) is True)
                owner = (self._owner_once_denial_hook_live(generation, owner_hook)
                         and self.owner_once_denial_pending(
                             chat_id=chat_id, user_id=uid,
                             reply_to_message_id=reply_id,
                         ) is True)
            except Exception:
                consent = owner = False
            # No current card, or an impossible duplicate ID across registries,
            # never selects an offer. Both still stay out of model turns.
            if consent == owner:
                await self._consent_denial_ack(chat_id, "Not applied.")
                return
            reason = text[5:].lstrip() or None
            received_at = page.native_at if page is not None else time.monotonic()
            fast = self._consent_denial_fast if consent else self._owner_once_denial_fast
            if key in fast or len(fast) >= 32:
                await self._consent_denial_ack(chat_id, "Not applied.")
                return
            hook = consent_hook if consent else owner_hook
            handler = (self._handle_consent_denial_reply if consent
                       else self._handle_owner_once_denial_reply)
            task = asyncio.create_task(handler(
                reason, chat_id, uid, message_id, reply_id, received_at, generation, hook,
            ))
            fast[key] = task
            task.add_done_callback(
                lambda done, k=key, tasks=fast: tasks.get(k) is done
                and tasks.pop(k, None)
            )
            return
        # A delivered clarification may be awaited by this chat's current lane.
        # Only fresh, directly authored, group-authorized text may bypass that lane.
        if (callable(self.pending_reply_handler) and up.get("message") is not None
                and not backfilled and text and attachment is None and seed is None
                and not private_restart_phrase
                and not any(msg.get(field) for field in (
                    "forward_origin", "forward_from", "forward_from_chat", "forward_sender_name"))):
            chat = msg.get("chat") or {}
            decision = self._gate(msg, uid, text)
            reply_id = (msg.get("reply_to_message") or {}).get("message_id")
            claimed_reason = (self.on_decision_reason and not is_command(text)
                              and reply_id is not None
                              and (self._reason_prompts_posting.get(chat_id)
                                   or self._claims_reason(chat_id, uid, reply_id)))
            if decision.action == ANSWER and not claimed_reason:
                metadata = {}
                if chat.get("type", "private") != "private":
                    metadata["chat_type"] = chat.get("type")
                if (topic := topic_id(msg)) is not None:
                    metadata["message_thread_id"] = topic
                try:
                    consumed = await self.pending_reply_handler(
                        decision.text, channel="telegram", chat_id=chat_id,
                        sender=str(uid), **metadata,
                    )
                except Exception:
                    logger.warning("Telegram pending reply not applied")
                    consumed = False
                if consumed is True:
                    return
        # Only a fresh, directly authored reply can explain a decision. Edited,
        # forwarded, attachment and command messages retain their existing paths.
        if (self.on_decision_reason and up.get("message") is not None and text
                and not backfilled and attachment is None and not is_command(text)
                and not private_restart_phrase
                and not any(msg.get(key) for key in ("forward_origin", "forward_from", "forward_from_chat", "forward_sender_name"))):
            reply_id = (msg.get("reply_to_message") or {}).get("message_id")
            if reply_id is not None and (self._reason_prompts_posting.get(chat_id)
                                         or self._claims_reason(chat_id, uid, reply_id)):
                # A reply the inbox claims (decided here, without side effects), or any reply
                # in a chat a reason prompt is still being posted to (its id is unknown until
                # Telegram answers, so this reply may answer it), is handled in the chat's
                # lane: what the chat said before it goes first, a tap read before it runs
                # before it (so a superseded prompt is refused), its acknowledgement keeps the
                # chat's order and voice marks, and polling and other chats never wait on it.
                # It is stamped from its page (see _reason_arrival): never later than when that
                # page came back, so the time it then waits in the lane, or behind a slow
                # update ahead of it in the page, never counts against it; and moved back by
                # Telegram's date for it, never before the previous page came back, so the
                # time the poll loop was busy before fetching it (reading an attachment, a
                # back-off) is credited within that bound.
                received_at = self._reason_arrival(msg, page)
                await self._flush_chat_turns(chat_id)

                async def handle_reply():
                    if await self._consumed_as_reason(text, chat_id, uid, reply_id, received_at):
                        return
                    await self._handle_message_content(
                        msg, uid, chat_id, text, attachment, inline=True,
                    )

                await self._in_chat(chat_id, handle_reply)
                return
            # H117: any other reply is queued, merged and flushed as if the hook were not wired.
        await self._handle_message_content(msg, uid, chat_id, text, attachment)

    def _restart_command_seed(self, up, msg, text, attachment):
        """Admit provenance only for an original text command in this bot's owner DM."""
        from ..command_source import TelegramCommandSeed

        sender = msg.get("from") or {}
        chat = msg.get("chat") or {}
        ids = (self._bot_id, up.get("update_id"), msg.get("message_id"),
               chat.get("id"), sender.get("id"))
        if (up.get("message") is None or not restart_command_text(text)
                or attachment is not None
                or msg.get("_backfilled") is True or msg.get("_pending_input_ineligible") is True
                or chat.get("type") != "private" or sender.get("is_bot") is not False
                or any(msg.get(key) for key in (
                    "forward_origin", "forward_from", "forward_from_chat", "forward_sender_name"))
                or any(type(value) is not int or not 0 < value <= (1 << 63) - 1 for value in ids)
                or ids[3] != ids[4] or not self._running
                or not self._owner_once_generation
                or self._verified_bot_generation != self._owner_once_generation):
            return None
        return TelegramCommandSeed(self, self._owner_once_generation, *ids, text)

    def _claims_reason(self, chat_id, uid, reply_id) -> bool:
        """Would the decision inbox take this reply as a rejection's reason right now? Asked
        from the poll loop, so only through the side-effect-free ``decision_reason_pending``;
        none wired, or one that raises, claims nothing and the reply stays an H117 piece."""
        pending = self.decision_reason_pending
        if pending is None:
            return False
        try:
            return bool(pending(chat_id=chat_id, user_id=uid, reply_to_message_id=reply_id))
        except Exception:
            logger.warning("Telegram decision-reason check failed; the reply is handled as a message",
                           exc_info=True)
            return False

    def _clock_reading(self):
        """``(now, wall)``: ``decision_reason_clock()`` and the host's wall clock, read back to
        back. None when no clock is wired or it fails (or reads no instant); ``wall`` is None
        when the wall clock cannot be read."""
        clock = self.decision_reason_clock
        if clock is None:
            return None
        try:
            now = clock()
        except Exception:
            if not self._reason_clock_failing:
                logger.warning("Telegram decision-reason clock failed; a reply is judged when it runs",
                               exc_info=True)
            self._reason_clock_failing = True
            return None
        self._reason_clock_failing = False
        if not _is_instant(now):
            return None
        try:
            wall = self._wall_clock()
        except Exception:
            wall = None
        return now, (wall if _is_instant(wall) else None)

    def _page_received(self) -> _Page:
        """Read once per getUpdates page, as it comes back: when it did, and when the page
        before it did. A page whose reading failed leaves the next one no previous page."""
        native_at = time.monotonic()
        reading = self._clock_reading()
        now, wall = reading if reading is not None else (None, None)
        previous, self._last_page_at = self._last_page_at, now
        return _Page(previous, now, wall, native_at)

    def _reason_arrival(self, msg: dict, page: Optional[_Page]):
        """The stamp of a claimed reply, on ``decision_reason_clock``: the instant its page came
        back, moved back by the reply's age on Telegram's ``date`` for it (as of the page's
        wall-clock reading), but never before the previous page came back:
        ``min(now, max(previous, now - max(0, wall - date)))``.

        What that guarantees: the stamp is never later than when the reply's page came back
        and never earlier than when the page before it did (the first bound wins should the
        clock ever step back between pages). Within those bounds it is only as exact as
        Telegram's clock and this host's wall clock agree, and ``date`` is whole seconds, so a
        reply can be credited up to a second early. A missing, non-finite or future ``date``
        (or one no float can hold: no date ever makes this raise), or no previous page (the
        first page, or one whose reading failed), gives the page's instant. The previous page
        is the one before that was not cut short: after handling a page raised midway, the
        updates it never reached come again on the next page, still bounded by the page
        before the failed one.
        An update handled outside the poll loop has no page: the clock is read now. None when
        no clock is wired or it fails; the hook is then called without ``received_at`` and
        judges the reply when it runs."""
        if page is None:
            reading = self._clock_reading()
            page = _Page(None, *reading) if reading is not None else None
        if page is None or page.now is None:
            return None
        date = msg.get("date")
        if page.previous is None or page.wall is None or not _is_instant(date):
            return page.now
        # float(date) cannot fail once it is an instant, and float arithmetic never raises (at
        # worst an infinity, which the bounds absorb), so no date can make this raise.
        return min(page.now, max(page.previous, page.now - max(0, page.wall - float(date))))

    async def _consumed_as_reason(self, text, chat_id, uid, reply_id, received_at=None) -> bool:
        """In the chat's lane: let the decision-reason hook save and acknowledge the reason.
        A decline runs the reply as a turn, and so does a hook that raises: the inbox can
        raise only before it has saved anything (never after the save), so a reply is never
        lost and a saved reason never also becomes a chat turn. ``received_at`` (when the
        reply arrived) is passed only when there is one, so a hook that takes none still works."""
        arrival = {} if received_at is None else {"received_at": received_at}
        try:
            return bool(await self.on_decision_reason(
                text, chat_id=chat_id, user_id=uid, reply_to_message_id=reply_id, **arrival,
            ))
        except Exception:
            logger.warning("Telegram decision-reason hook failed; the reply is handled as a message",
                           exc_info=True)
            return False

    async def _handle_message_content(
        self, msg, uid, chat_id, text, attachment, *, inline=False,
    ) -> None:
        scope = _TurnScope(self, chat_id, topic_id(msg))
        token = _TOPIC_REPLY.set(scope)
        try:
            with self._keyed_turn(chat_id, uid, scope.message_thread_id, msg.get("_update_id"), scope="read"):
                await self._handle_message_content_scoped(msg, uid, chat_id, text, attachment, inline=inline)
        finally:
            scope.running = False
            _TOPIC_REPLY.reset(token)

    async def _handle_message_content_scoped(
        self, msg, uid, chat_id, text, attachment, *, inline=False,
    ) -> None:
        """Apply the message gate; an already queued reply stays in its lane."""
        chat = msg.get("chat") or {}
        session_meta = {}
        if (attachment is not None or msg.get("_pending_input_ineligible")
                or (chat.get("type") == "private" and plaintext_restart(text))):
            session_meta["pending_input_eligible"] = False
        if chat.get("type", "private") != "private":
            session_meta["chat_type"] = chat.get("type")
        topic = topic_id(msg)
        if topic is not None:
            session_meta["message_thread_id"] = topic
        # A caption is the sender's own words about what they sent,
        # so it is what the group gate must judge and what the turn
        # carries — with its own entity list, or an @mention in a
        # caption would not count as addressing the bot.
        spoken = turn_text(attachment, text) if attachment else text
        decision = self._gate(msg, uid, spoken, hours=True)
        # H111: outside the hours of a direct chat the gateway still decides who is told what.
        closed = (decision.reason == inbound_policy.OUTSIDE_HOURS and decision.action == inbound_policy.DROP
                  and chat.get("type", "private") == "private")
        if decision.action == OBSERVE:
            self.inbound.note("telegram", chat_id, topic, decision.reason)
            if decision.text:
                observed = decision.text
                if inline:
                    await self.receive(
                        observed, chat_id=chat_id, sender=str(uid), observe_only=True,
                        **session_meta,
                    )
                else:
                    await self._flush_all_turns()
                    await self._in_chat(chat_id, lambda: self.receive(
                        observed, chat_id=chat_id, sender=str(uid), observe_only=True,
                        **session_meta,
                    ))
            return
        if decision.action != ANSWER and not closed:
            logger.debug("Ignored message (%s)", decision.reason)
            self.inbound.note("telegram", chat_id, topic, decision.reason)
            return
        if await self._refused_as_stale(msg, uid, chat_id, decision.text):
            return
        written_at = _written_at(msg)
        from ..command_source import TelegramCommandSeed

        seed = msg.get("_command_seed")
        if (type(seed) is TelegramCommandSeed and attachment is None
                and decision.text == text == seed.text
                and chat.get("type") == "private"):
            session_meta["_command_seed"] = seed
            session_meta["pending_input_eligible"] = False
        # Pending replies were intercepted in _handle_update. This admitted
        # message must signal before batching and the occupied chat lane.
        if callable(self.pre_turn_interrupt) and not closed:
            with inbound_policy.written(written_at):
                self.pre_turn_interrupt(
                    channel="telegram", sender=str(uid), chat_id=chat_id,
                    message_thread_id=topic, text=decision.text, chat_type=chat.get("type", "private"))
        session_meta["_message_id"] = msg.get("message_id")
        session_meta["_reply_to"] = (msg.get("reply_to_message") or {}).get("message_id")
        turn = decision.text
        held = (closed or attachment is not None) and self._held_sender(uid)
        if attachment is not None and (closed or held):
            # H059: the same ladder as text. The kind stands in for a missing caption, so the
            # gateway has a message to hold.
            turn = turn or f"[{attachment.kind}]"
        elif attachment is not None and not is_command(decision.text):
            # A command written under a file runs as it is: the file is not fetched, and what
            # it says does not become the command's arguments.
            logger.info("Telegram inbound media: %s", attachment.to_dict())
            with inbound_policy.written(written_at):
                shown = self.typing_target({**session_meta, "chat_id": chat_id, "sender": uid})
            async with self.typing(shown):
                read, why = await self._read_attachment(
                    attachment, decision.text, chat_id, uid)
            if read:
                turn = read
            else:
                # Nothing was read. Say exactly that, rather than
                # answering about a file nobody opened — and rather
                # than arriving into silence, which is what this
                # whole path exists to stop.
                # A service line: text only, never spoken, and it never takes the voice
                # mark of a voice-note turn still running in this chat.
                await self.send(describe(attachment, note=why), chat_id=chat_id, voice=False)
        # Pass the sender id so the gateway's H12.19 pairing gate can
        # hold unknown senders for approval (no-op unless enabled). H117: the
        # piece is held so a burst from this sender becomes one turn.
        if turn and turn != decision.text and await self._refused_as_stale(msg, uid, chat_id, turn):
            return                      # a voice note says what a typed text could
        if turn:
            update_id = msg.get("_update_id")
            if inline:
                with (self._keyed_turn(chat_id, uid, session_meta.get("message_thread_id"), update_id),
                      inbound_policy.written(written_at)):
                    await self._run_turn(chat_id, uid, turn, **session_meta)
            else:
                # H111: a burst is judged by one moment, so what was written outside the hours is
                # no part of one: a backlog holds messages of the night and of the morning.
                await self._queue_turn(chat_id, uid, turn, _alone=closed and not held, _update_id=update_id,
                                       _written_at=written_at, **session_meta)

    def _keyed_turn(self, chat_id, uid, topic, update_id, *, scope: str = "answer"):
        """H081 — the turn that answers *update_id*: handled a second time, it has the same keys.
        A burst merged into one turn is known by its first message's update."""
        inbound = None if type(update_id) is not int else [str(self.token).split(":", 1)[0], topic, update_id]
        return turn_key.turn(self.channel_id, chat_id, sender=uid, topic=topic, inbound=inbound, scope=scope)

    async def _queue_turn(self, chat_id, uid, turn: str, *, _alone: bool = False, **session_meta) -> None:
        taken = session_meta.get("_update_id")
        if type(taken) is int:
            self._still_waiting().add(taken)        # H116: until its turn begins
        if not self._batch.enabled:
            await self._deliver_turn(chat_id, uid, turn, **session_meta)
            return
        key = (chat_id, str(uid))
        if session_meta.get("message_thread_id") is not None:
            key += (session_meta["message_thread_id"],)
        if (_alone or is_command(turn) or
                (session_meta.get("chat_type", "private") == "private"
                 and plaintext_restart(turn))):
            # The command plane answers a turn that is the command alone: what was held
            # goes first, then the command on its own (merged, /stop would be chat).
            await self._flush_turn(key)
            await self._deliver_turn(chat_id, uid, turn, **session_meta)
            return
        metadata = self._batch_session_meta.setdefault(key, dict(session_meta))
        if session_meta.get("pending_input_eligible", True) is not True:
            # Coalescing must never erase the restriction on any included piece.
            metadata["pending_input_eligible"] = False
        metadata["_message_id"] = session_meta.get("_message_id")
        metadata["_updates"] = (*metadata.get("_updates", ()), taken)
        if self._batch.add(key, turn):
            await self._flush_turn(key)

    async def _flush_turn(self, key) -> None:
        held = self._batch.pop(key)
        meta = self._batch_session_meta.pop(key, {})
        if held is not None and held.text:
            await self._deliver_turn(key[0], key[1], held.text, **meta)

    async def _flush_all_turns(self) -> None:
        for key in self._batch.held_keys():
            await self._flush_turn(key)

    async def _flush_chat_turns(self, chat_id) -> None:
        """Hand over every batch held for *chat_id*, oldest first (any sender).

        Every sender's held pieces in that chat, on purpose: a claimed reason reply must wait
        behind everything the chat said before it. The cost is that in a group owner chat
        another member's burst held at that moment is split in two turns."""
        for key in self._batch.held_keys():
            if key[0] == chat_id:
                await self._flush_turn(key)

    async def _deliver_turn(self, chat_id, uid, turn: str, *, _update_id=None, _written_at=None,
                            _updates=None, **session_meta) -> None:
        mark = (chat_id, str(uid))
        if session_meta.get("message_thread_id") is not None:
            mark += (session_meta["message_thread_id"],)
        beside = self.beside_lane(turn)
        arrived = time.perf_counter()
        sign = None

        async def run(spoken):
            self._waiting_signs.discard(sign)
            self._begun(_updates or (_update_id,))
            token = MESSAGE_ARRIVED.set(arrived)
            try:
                async with turn_sign.waited(sign):
                    with (self._keyed_turn(chat_id, uid, session_meta.get("message_thread_id"), _update_id),
                          inbound_policy.written(_written_at)):
                        await self._run_turn(chat_id, uid, turn, spoken=spoken, **session_meta)
            finally:
                MESSAGE_ARRIVED.reset(token)

        if beside or self._refused_here(chat_id, uid, turn, session_meta):
            # H414: a /btw is asked beside the running turn, so it does not queue behind
            # that chat's lane. It has a lane of its own (still counted by settle/drain),
            # takes no voice mark, and the held pieces were already flushed in order.
            # H058: so is a command this sender may not run here — it changes nothing, and
            # its refusal is answered at once instead of after the chat's running turn, on
            # a lane of its own: never behind a /btw still waiting on its model call. H072:
            # nor is a look at, or a stop of, background work.
            if chat_id is None or self._lanes is None:
                await run(False)
            else:
                self.run_in_session((beside or "refused", chat_id), lambda: run(False))
            return
        spoken = mark in self._voice_pending
        self._voice_pending.discard(mark)
        sign = self._sign_while_waiting(chat_id, uid, _written_at, session_meta)
        if sign is not None:
            self._waiting_signs.add(sign)
        await self._in_chat(chat_id, lambda: run(spoken))

    def _refused_here(self, chat_id, uid, turn: str, session_meta: dict) -> bool:
        """H058 — whether *turn* is a command this sender may not run in this chat (judged by
        the hub through ``pre_turn_refused``; a missing or failing probe says no). Plain text
        is asked too: the owner's ``sessions.reset_triggers`` may name a text that is no
        ``/command`` ("start over"), and only the hub knows them."""
        probe = self.pre_turn_refused
        if not callable(probe) or not isinstance(turn, str):
            return False
        try:
            return probe(channel="telegram", sender=str(uid), chat_id=chat_id, text=turn,
                         chat_type=session_meta.get("chat_type", "private")) is True
        except Exception:
            logger.warning("Telegram command access probe unavailable", exc_info=True)
            return False

    async def _in_chat(self, chat_id, work) -> None:
        """Run *work* after everything already queued for *chat_id* (H677): in that chat's
        lane while the poll loop runs — the loop goes straight back to reading — and
        inline otherwise. Work with no chat waits for every lane first."""
        lanes = self._lanes
        if lanes is None:
            await work()
        elif chat_id is None:
            await lanes.settle()
            await work()
        else:
            self.run_in_session(chat_id, work)

    async def _run_turn(self, chat_id, uid, turn: str, *, spoken: bool = False, **session_meta) -> None:
        # Only this turn's own replies (sent in its context, see _RUNNING_TURN) may take the
        # chat's voice mark, and only while it runs.
        scope = _TurnScope(self, chat_id, session_meta.get("message_thread_id"), session_meta.pop("_message_id", None),
                           session_meta.pop("_reply_to", None))
        scope.asker = str(uid or "")
        token = _RUNNING_TURN.set(scope)
        topic_token = _TOPIC_REPLY.set(scope)
        owner_source = OwnerReplySource(
            self, self._owner_once_generation or "", chat_id, uid, asyncio.current_task(),
        )
        owner_token = bind_owner_reply_source(owner_source)
        seed = session_meta.pop("_command_seed", None)
        if spoken:
            self._voice_turns.add(chat_id)
        try:
            from ..command_source import (TelegramCommandCandidate, TelegramCommandSeed,
                                          bind_candidate, candidate_live)

            candidate = None
            if type(seed) is TelegramCommandSeed:
                candidate = TelegramCommandCandidate(
                    seed.adapter, seed.generation, seed.bot_id, seed.update_id,
                    seed.message_id, seed.chat_id, seed.sender_id, seed.text,
                    asyncio.current_task(),
                )
                if not candidate_live(candidate, adapter=self, text=turn,
                                      sender=uid, chat_id=chat_id):
                    candidate = None
            if candidate is None:
                answer = await self.receive(turn, chat_id=chat_id, sender=str(uid), **session_meta)
            else:
                with bind_candidate(candidate):
                    answer = await self.receive(turn, chat_id=chat_id, sender=str(uid),
                                                provider_id=candidate.provider_id, **session_meta)
            if isinstance(answer, HeldReply) and "chat_type" not in session_meta:
                # H059: only a hold has no turn to answer it; every other string returned
                # here was already delivered by the turn. Direct chats only, text only.
                await self.send(str(answer), chat_id=chat_id, voice=False, plain=True)
        finally:
            # A turn the router answered with nothing must not leave
            # its voice mark behind for the next, typed, question.
            self._voice_turns.discard(chat_id)
            scope.running = False
            close_owner_reply_source(owner_source, owner_token)
            _RUNNING_TURN.reset(token)
            _TOPIC_REPLY.reset(topic_token)

    async def _handle_owner_once_callback(
        self, cb: dict, nonce: str, choice: str, generation: str,
        callback_hook: Callable, pending_hook: Callable,
    ) -> None:
        """Dispatch a registered nonce outside the occupied chat lane."""
        uid = (cb.get("from") or {}).get("id")
        message = cb.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        try:
            if (not self._owner_once_live(generation)
                    or self.on_owner_once_callback is not callback_hook
                    or self.owner_once_pending is not pending_hook
                    or pending_hook(cb) is not True):
                await self._answer_callback(cb.get("id", ""), "Not applied.")
                return
            result = await callback_hook(
                nonce, choice, chat_id=chat_id, user_id=uid,
                message_id=message.get("message_id"),
            )
            await self._answer_callback(
                cb.get("id", ""),
                (f"OK: {choice}" if type(result) is str and result.strip()
                 and self._owner_once_live(generation)
                 and self.on_owner_once_callback is callback_hook else "Not applied."),
            )
        except Exception:
            logger.warning("Owner-once callback dispatch failed")
            await self._answer_callback(cb.get("id", ""), "Not applied.")

    async def _handle_consent_callback(
        self, cb: dict, nonce: str, choice: str, generation: str,
        callback_hook: Callable, pending_hook: Callable,
    ) -> None:
        """Dispatch a registered reusable choice outside its occupied chat lane."""
        uid = (cb.get("from") or {}).get("id")
        message = cb.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        try:
            if (not self._owner_once_live(generation)
                    or self.on_consent_callback is not callback_hook
                    or self.consent_pending is not pending_hook
                    or pending_hook(cb) is not True):
                await self._answer_callback(cb.get("id", ""), "Not applied.")
                return
            result = await callback_hook(
                nonce, choice, chat_id=chat_id, user_id=uid,
                message_id=message.get("message_id"),
            )
            await self._answer_callback(
                cb.get("id", ""),
                (f"OK: {choice}" if type(result) is str and result.strip()
                 and self._owner_once_live(generation)
                 and self.on_consent_callback is callback_hook else "Not applied."),
            )
        except Exception:
            logger.warning("Reusable-consent callback dispatch failed")
            await self._answer_callback(cb.get("id", ""), "Not applied.")

    async def _consent_denial_ack(self, chat_id: int, message: str) -> None:
        try:
            await self.send(message, chat_id=chat_id, voice=False, plain=True)
        except Exception:
            logger.warning("Reusable-consent denial acknowledgement failed")

    async def _handle_consent_denial_reply(
        self, reason: str | None, chat_id: int, user_id: int, message_id: int,
        reply_id: int,
        received_at: float | None, generation: str, hook: Callable,
    ) -> None:
        try:
            if (not self._consent_denial_hook_live(generation, hook)
                    or self.on_consent_denial_reply is not hook):
                result = None
            else:
                result = await hook(
                    reason, chat_id=chat_id, user_id=user_id,
                    message_id=message_id, reply_to_message_id=reply_id,
                    received_at=received_at,
                )
            answer = ("Denied." if result == "accepted" else
                      "Use a reason of at most 280 characters." if result == "invalid_reason"
                      else "Not applied.")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Reusable-consent denial dispatch failed")
            answer = "Not applied."
        await self._consent_denial_ack(chat_id, answer)

    async def _handle_owner_once_denial_reply(
        self, reason: str | None, chat_id: int, user_id: int, message_id: int,
        reply_id: int, received_at: float | None, generation: str, hook: Callable,
    ) -> None:
        try:
            if (not self._owner_once_denial_hook_live(generation, hook)
                    or self.on_owner_once_denial_reply is not hook):
                result = None
            else:
                result = await hook(
                    reason, chat_id=chat_id, user_id=user_id,
                    message_id=message_id, reply_to_message_id=reply_id,
                    received_at=received_at,
                )
            answer = ("Denied." if result == "accepted" else
                      "Use a reason of at most 280 characters." if result == "invalid_reason"
                      else "Not applied.")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("Owner-once denial dispatch failed")
            answer = "Not applied."
        await self._consent_denial_ack(chat_id, answer)


    async def _maybe_pair_deeplink(self, text: str, uid, chat_id, *, in_room: bool = False) -> bool:
        """Redeem a ``/start <token>`` deeplink. True when this message was one.

        Returning True swallows the message deliberately: the payload is a live
        credential until it is spent, so it must not reach the orchestrator, the
        transcript, or a log line. A plain ``/start`` with no payload is not a
        pairing attempt and falls through to normal handling.

        The reply is the same length either way — "paired" or "that link is not
        valid" — and never says *why* a token failed. Wrong, spent and expired are
        indistinguishable from outside on purpose. Either is a service line
        (``voice=False``): never spoken, and it never takes the voice mark of a
        voice-note turn still running in the chat. A refusal in a room says
        nothing, and neither do those ``_link_refusal_silent`` names.
        """
        stripped = str(text or "").strip()
        if not stripped.startswith("/start"):
            return False
        parts = stripped.split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            return False  # bare /start — an ordinary message
        token = parts[1].strip()
        pairing = self._pairing
        if pairing is None:
            # Not wired to the shared store. Opening one here is the bug this branch
            # exists to prevent — see ``__init__`` — so refuse instead, in the same
            # words as a bad token: the sender learns nothing, and the log says why.
            logger.warning("Telegram deeplink pairing refused: no shared pairing store is wired")
            if not in_room:
                await self.send("That pairing link is not valid.", chat_id=chat_id, voice=False)
            return True
        try:
            result = pairing.redeem_deeplink(token, "telegram", str(uid))
        except Exception:
            # Never leak the token or the failure detail through an exception path.
            logger.warning("Telegram deeplink pairing failed")
            result = {"ok": False}
        if result.get("ok"):
            logger.info("Telegram sender paired by deeplink: %s", log_safe(uid))
            await self.send("Paired. This device can now talk to Nerva.", chat_id=chat_id, voice=False)
        elif not in_room and not _link_refusal_silent(pairing, uid):
            await self.send("That pairing link is not valid.", chat_id=chat_id, voice=False)
        return True

    def _may_search_inline(self, uid: int) -> bool:
        """H682: the gates a message from this person would pass in their direct chat. An adapter
        with neither an owner list nor a pairing store cannot tell, and says no."""
        if not self.allowed_users and self._pairing is None:
            return False
        try:
            return self.may_receive(uid, uid) is True
        except Exception:
            logger.warning("Telegram inline query not judged", exc_info=True)
            return False

    def _take_inline_query(self, query) -> None:
        """H682: what a person typed after the bot's name, in any chat. It is answered beside the
        chats' lanes; a newer query of theirs replaces one still being answered, and people the
        bot does not talk to can never hold all the places."""
        query = query if isinstance(query, dict) else {}
        uid, asked = (query.get("from") or {}).get("id"), query.get("id")
        if (type(uid) is not int or uid <= 0 or type(asked) is not str or not 0 < len(asked) <= 128
                or not self._running or self.client.is_closed):
            return
        admitted = self._may_search_inline(uid)
        earlier = self._inline_fast.pop(uid, None)
        if earlier is not None:
            earlier.cancel()
        if len(self._inline_fast) >= (32 if admitted else 8):
            return
        task = asyncio.create_task(self._answer_inline_query(query, uid, admitted), name="telegram-inline-query")
        self._inline_fast[uid] = task
        task.add_done_callback(lambda done, key=uid: self._inline_fast.get(key) is done
                               and self._inline_fast.pop(key, None))

    async def _answer_inline_query(self, query: dict, uid: int, admitted: bool) -> None:
        """One page of what *uid* may run; an empty one, told apart by nothing, for a person the
        bot does not answer. The text of a result is what the person typed, so it is sent as it is."""
        rows, following = [], ""
        try:
            if admitted and callable(self.inline_catalogue):
                rows, following = await asyncio.to_thread(
                    lambda: inline_picker.pick(self.inline_catalogue(uid), query.get("query"), query.get("offset")))
        except Exception:
            logger.warning("Telegram inline query: the commands could not be listed", exc_info=True)
        if not self._running or self.client.is_closed:
            return
        try:
            response = await self._post(f"{self.api_base}/answerInlineQuery", json={
                "inline_query_id": query["id"], "results": rows, "next_offset": following,
                "is_personal": True, "cache_time": INLINE_CACHE_S})
            if not self._method_accepted(response):
                logger.debug("Telegram did not take the answer to an inline query")
        except Exception as exc:
            logger.debug("Telegram inline query not answered: %s", type(exc).__name__)

    async def _handle_card_callback(self, cb: dict):
        """One tap that shows or answers a request; the hub decides whether it is the owner's (H487)."""
        uid = (cb.get("from") or {}).get("id")
        if self.allowed_users and uid not in self.allowed_users:
            return
        hook, notice = self.on_card_callback, "Not applied."
        try:
            if callable(hook):
                chat = ((cb.get("message") or {}).get("chat") or {}).get("id")
                notice = str(await hook(cb.get("data"), chat_id=chat, user_id=uid) or notice)
        except Exception:
            logger.warning("Telegram request tap not applied", exc_info=True)
        await self._answer_callback(cb.get("id") or "", notice)

    async def _handle_callback(self, cb: dict):
        """Parse an inline-button tap and dispatch to on_callback."""
        from ..autonomy.inbox import parse_callback_data
        uid = (cb.get("from") or {}).get("id")
        if self.allowed_users and uid not in self.allowed_users:
            return
        parsed = parse_callback_data(cb.get("data", ""))
        if not parsed or not self.on_callback:
            await self._answer_callback(cb.get("id", ""))
            return
        task_id, action = parsed
        chat_id = ((cb.get("message") or {}).get("chat") or {}).get("id")
        try:
            result = await self.on_callback(task_id, action, chat_id=chat_id, user_id=uid)
            await self._answer_callback(
                cb.get("id", ""),
                f"OK: {action}" if type(result) is str and result.strip() else "Not applied.",
            )
        except Exception as e:
            logger.warning(f"Telegram callback dispatch error: {e}")
            await self._answer_callback(cb.get("id", ""), "Not applied.")

    # ---- inbound media ----------------------------------------------------

    #: One path segment as Telegram spells them (``photos``, ``file_0.jpg``).
    #: A ``file_path`` is a value from the network, so it is checked segment by
    #: segment before it is pasted into a URL that carries the bot token —
    #: otherwise a hostile one could redirect that request, and the token with
    #: it, at a host of the sender's choosing. The alphabet has no ``:``, ``/``
    #: or whitespace, so a scheme, an authority or a forged line cannot survive.
    _FILE_PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

    def _safe_file_path(self, file_path: object) -> str:
        """Return ``file_path`` if Telegram-shaped, else "" — never a partial fix-up.

        Rejecting outright rather than sanitising is deliberate: a "cleaned" path
        is still a path someone else chose, and there is no legitimate case where
        Telegram hands back something this refuses.
        """
        path = file_path if isinstance(file_path, str) else ""
        if not path or len(path) > 512:
            return ""
        # An empty segment is a leading, trailing or doubled slash; "." and ".."
        # are traversal. Neither can appear in a real Telegram file_path.
        segments = path.split("/")
        if any(seg in ("", ".", "..") or not self._FILE_PATH_SEGMENT_RE.match(seg)
               for seg in segments):
            return ""
        return path

    async def _download_file(self, file_id: str, max_bytes: int) -> bytes:
        """Fetch one attachment's bytes, bounded by what actually arrives.

        The cap is enforced against the stream, not against ``file_size``: the
        declared size is a number in an update, and believing it would let a
        message that claims 1 KB spend the host's memory. The transfer is
        abandoned the moment it crosses the ceiling, with :class:`MediaTooLarge`.
        """
        resp = await self.client.get(f"{self.api_base}/getFile",
                                     params={"file_id": file_id}, timeout=15.0)
        resp.raise_for_status()
        found = resp.json().get("result") or {}
        said = found.get("file_size")
        if type(said) is int and said > max_bytes:
            raise MediaTooLarge
        path = self._safe_file_path(found.get("file_path"))
        if not path:
            logger.warning("Telegram getFile returned an unusable file_path")
            return b""
        url = f"https://{TELEGRAM_API_HOST}/file/bot{self.token}/{path}"
        buf = bytearray()
        async with self.client.stream("GET", url, timeout=httpx.Timeout(15.0, read=60.0)) as r:
            r.raise_for_status()
            async for piece in r.aiter_bytes():
                buf.extend(piece)
                if len(buf) > max_bytes:
                    # Stop reading; the context manager closes the response.
                    logger.info("Telegram download exceeded %d bytes; abandoned", max_bytes)
                    raise MediaTooLarge
        return bytes(buf)

    async def _fetch(self, attachment, max_bytes: int) -> bytes:
        """One attachment's bytes, or b"" when they could not be had. A file whose message
        already says it is over the limit is not asked for."""
        if attachment.size > max_bytes:
            raise MediaTooLarge
        try:
            return await self._download_file(attachment.file_id, max_bytes)
        except MediaTooLarge:
            raise
        except Exception as e:
            # The type only: an httpx error spells out the address, and the bot's key is in it.
            logger.warning("Telegram %s download failed: %s", attachment.kind, type(e).__name__)
            return b""

    async def _read_attachment(self, attachment, spoken: str, chat_id, uid) -> tuple[str, str]:
        """Turn one readable attachment into a turn, or into the reason it is not.

        Returns ``(turn_text, note)``: exactly one is ever non-empty. The two
        readers stay separate on purpose — a photo description is a machine's
        observation of someone else's bytes and travels fenced, while a
        transcript is the sender's own words and travels as an ordinary turn
        (see :mod:`inbound_voice`). Collapsing them into one "read the file"
        helper would lose that distinction, which is the security design.
        """
        if not attachment.readable:
            return "", ""
        if not self._media_sender_allowed(uid):
            return "", "the sender is not paired"
        # Reading takes seconds; say so rather than leaving the chat silent.
        await self.send_action(chat_id, "typing")
        if attachment.kind == KIND_LOCATION:
            if not self._owner_private_chat(chat_id, uid):
                return "", inbound_place.OWNER_ONLY
            return inbound_place.turn_text(attachment.place, live=attachment.live), ""
        if attachment.kind == KIND_PHOTO:
            description = await self._read_image(attachment)
            logger.info("Telegram photo read: %s", description.to_dict())
            return ((image_turn_text(description, spoken), "") if description.ok
                    else ("", _unread(description, read_note)))
        if attachment.kind == KIND_STICKER:
            description = await self._read_sticker(attachment, uid)
            logger.info("Telegram sticker read: %s", description.to_dict())
            return ((sticker_turn_text(description, spoken), "") if description.ok
                    else ("", _unread(description, sticker_note)))
        if attachment.kind == KIND_DOCUMENT:
            document = await self._read_document(attachment)
            if not document.ok:
                return "", _unread(document, document_note)
            if said := document_told(document):
                await self.send(said, chat_id=chat_id, voice=False)
            return document_turn_text(document, spoken), ""
        if attachment.kind in (KIND_VIDEO, KIND_VIDEO_NOTE, KIND_ANIMATION):
            video_res = await self._read_video(attachment)
            logger.info("Telegram %s read: %s", attachment.kind, video_res.to_dict())
            return ((video_turn_text(video_res, spoken), "") if video_res.ok
                    else ("", _unread(video_res, video_note)))
        if attachment.kind == KIND_AUDIO:
            # Someone's recording, not the sender speaking: fenced, and it takes no voice mark.
            transcript = await self._read_voice(attachment)
            logger.info("Telegram audio read: %s", transcript.to_dict())
            if not transcript.ok:
                return "", _unread(transcript, voice_note)
            if transcript.cut:
                await self.send(AUDIO_CUT_LINE, chat_id=chat_id, voice=False)
            return audio_turn_text(transcript, spoken), ""
        if attachment.kind == KIND_VOICE:
            transcript = await self._read_voice(attachment)
            logger.info("Telegram voice read: %s", transcript.to_dict())
            self.line.said("heard", chat_id, uid, transcript.to_dict())
            if not transcript.ok:
                return "", _unread(transcript, voice_note)
            # The reply to this turn answers speech: `/voice voice` keys on the mark,
            # which this sender's turn takes with it when it is delivered (H677).
            mark = (chat_id, str(uid))
            topic = self._topic_args(chat_id).get("message_thread_id")
            if topic is not None:
                mark += (topic,)
            self._voice_pending.add(mark)
            if self._echo_transcripts():
                # Hermes `stt_echo_transcripts`: say what was heard before answering
                # it, so a misheard note is caught by the person who sent it. A
                # service line — it is never itself spoken, and it never spends the
                # mark above.
                await self.send(echo_line(transcript), chat_id=chat_id, voice=False)
            if transcript.cut:
                await self.send(CUT_LINE, chat_id=chat_id, voice=False)
            return voice_turn_text(transcript, spoken), ""
        # A kind in READABLE_KINDS with no branch here would silently answer
        # nothing; say so instead, and the descriptor invariant catches the
        # declaration half.
        logger.warning("Telegram: %s is readable but has no reader", attachment.kind)
        return "", ""

    def _owner_private_chat(self, chat_id, uid) -> bool:
        """Is this the owner, in their own direct chat? Not known means no."""
        if type(chat_id) is not int or chat_id != uid or not callable(self.is_owner_chat):
            return False
        try:
            return self.is_owner_chat(chat_id) is True
        except Exception:
            logger.debug("Telegram owner chat probe failed", exc_info=True)
            return False

    def _media_sender_allowed(self, uid) -> bool:
        """Do not fetch sender bytes ahead of the Gateway's pairing admission."""
        if type(uid) is not int or uid <= 0:
            return False
        if self.allowed_users and uid in self.allowed_users:
            return True
        if self._pairing is None:
            from .pairing import pairing_enabled
            return not pairing_enabled()
        try:
            return self._pairing.is_allowed("telegram", str(uid)) is True
        except Exception:
            return False

    async def _read_document(self, attachment) -> InboundDocumentText:
        if self._document_reader is None:
            self._document_reader = InboundDocumentReader()
        reader = self._document_reader
        refused = reader.refusal(attachment.filename)
        if refused is not None:
            return refused
        try:
            data = await self._fetch(attachment, reader.max_bytes)
        except MediaTooLarge:
            return InboundDocumentText(False, reason=DOCUMENT_REASON_TOO_LARGE)
        if not data:
            return InboundDocumentText(False, reason=DOCUMENT_REASON_DOWNLOAD)
        return await reader(data, filename=attachment.filename)

    async def _read_sticker(self, attachment, uid) -> Description:
        if self._image_reader is None:
            self._image_reader = InboundImageReader.from_env()
        return await self._sticker_captioner.describe(
            attachment, reader=self._image_reader, download=self._download_file,
            allowed=lambda: self._media_sender_allowed(uid),
        )

    async def _read_video(self, attachment) -> VideoUnderstanding:
        if self._video_reader is None:
            if self._image_reader is None:
                self._image_reader = InboundImageReader.from_env()
            if self._voice_reader is None:
                self._voice_reader = InboundVoiceReader()
            self._video_reader = InboundVideoReader(
                image_reader=self._image_reader,
                voice_transcriber=self._voice_reader,
            )
        reader = self._video_reader
        refused = reader.refusal()
        if refused is not None:
            return refused
        try:
            data = await self._fetch(attachment, reader.max_bytes)
        except MediaTooLarge:
            return VideoUnderstanding(False, reason=VIDEO_REASON_TOO_LARGE)
        if not data:
            return VideoUnderstanding(False, reason=REASON_DOWNLOAD)
        return await reader(data)

    async def _read_voice(self, attachment) -> Transcript:
        """Download and transcribe one voice note or audio file. Failures are Transcripts, not raises. One
        whose message already says it is too long is never fetched (H109)."""
        if self._voice_reader is None:
            self._voice_reader = InboundVoiceReader()
        reader = self._voice_reader
        refused = reader.refusal(attachment.duration)
        if refused is not None:
            return refused
        try:
            data = await self._fetch(attachment, reader.max_bytes)
        except MediaTooLarge:
            return Transcript(False, reason=VOICE_REASON_TOO_LARGE)
        if not data:
            return Transcript(False, reason=VOICE_REASON_DOWNLOAD)
        # The language the owner set for every way of being heard, not a fixed one.
        return await reader(data, language=str(get_value("voice", "stt_language", "ro") or "ro"))

    # ── the spoken half (H071) ──────────────────────────────────────────────

    @staticmethod
    def _echo_transcripts() -> bool:
        return bool(get_value("voice", "stt_echo_transcripts", False))

    def _voice_mode_store(self) -> voice_mode.VoiceModeStore:
        if self._voice_modes is None:
            self._voice_modes = voice_mode.default_store()
        return self._voice_modes

    async def _after_reply(self, chat_id, text: str, *, speak: bool = True) -> None:
        """After the words landed: a voice note too, when this chat asked for one.

        Reached only from a delivery that succeeded, so the mode can never hand a
        chat as audio what it was not going to receive as text — whether to reply
        at all was decided upstream and stays decided. A failure anywhere below
        costs the voice note and nothing else, and is logged as a reason, never
        as the reply.
        """
        if not speak:
            return
        # The voice mark belongs to the running turn of this chat: only a reply sent in that
        # turn's context, while it runs, takes it (_RUNNING_TURN, which says how far that
        # context reaches). Any other send (a digest or an outbound notice sent outside it,
        # another chat's turn, a task an earlier turn left running) is judged as a reply to a
        # typed question and leaves the mark to the turn's own answer.
        scope = _RUNNING_TURN.get()
        inbound_voice = False
        if scope is not None and scope.answers(self, chat_id):
            inbound_voice = chat_id in self._voice_turns
            self._voice_turns.discard(chat_id)
            self.line.said("answered", chat_id, None, {"chars": len(text)})
        try:
            mode = self._voice_mode_store().get("telegram", chat_id)
        except Exception:
            logger.debug("Telegram voice mode lookup failed; staying text-only", exc_info=True)
            return
        if not voice_mode.wants_voice(mode, inbound_voice=inbound_voice):
            return
        reading = asyncio.create_task(self._read_aloud(chat_id, text), name="telegram-reading")
        entry = (str(chat_id), str(self._topic_args(chat_id).get("message_thread_id", "")),
                 scope.asker if scope is not None and scope.answers(self, chat_id) else "", reading)
        self._readings.add(entry)
        try:
            await asyncio.wait({reading})
        finally:
            # A turn that is stopped takes its reading along; a reading that is stopped ends alone.
            self._readings.discard(entry)
            reading.cancel()
        if not reading.cancelled() and (failed := reading.exception()) is not None:
            raise failed

    def stop_reading(self, chat: str, topic: str = "", *, asker: str | None = None) -> bool:
        found = [task for where, thread, person, task in self._readings
                 if (where, thread) == (str(chat), topic) and asker in (None, person) and not task.done()]
        for task in found:
            task.cancel()
        return bool(found)

    async def _read_aloud(self, chat_id, text: str) -> None:
        """Speak one delivered reply and send the clips."""
        async with self._recording(chat_id) as recording:
            speech = await self._speak(chat_id, text, recording)
            if not speech.parts:
                logger.info("Telegram spoken reply skipped: %s", speech.to_dict())
                self.line.said("spoken", chat_id, None, speech.to_dict())
                return
            sent, clips = await self._send_speech(chat_id, speech)
        report = {**speech.to_dict(), "clips": clips, "sent": sent}
        if not clips or sent < clips:
            report.update(ok=False, reason=REASON_PARTIAL if sent else REASON_SEND)
            logger.info("Telegram spoken reply not delivered: %s", report)
        self.line.said("spoken", chat_id, None, report)
        if 0 < sent < clips:
            await self.send(f"Only {sent} of {clips} parts of the voice note arrived. {REST_IN_TEXT}",
                            chat_id=chat_id, voice=False, plain=True)

    @contextlib.asynccontextmanager
    async def _recording(self, chat_id):
        """Yields what starts the "recording a voice message" sign; it is shown again until the block ends."""
        beat: Optional[asyncio.Task] = None

        async def again() -> None:
            while True:
                await asyncio.sleep(RECORDING_SIGN_S)
                await self.send_action(chat_id, "record_voice")

        async def start() -> None:
            nonlocal beat
            await self.send_action(chat_id, "record_voice")
            beat = asyncio.create_task(again(), name="telegram-recording")

        try:
            yield start
        finally:
            if beat is not None:
                beat.cancel()
                await asyncio.wait({beat})

    async def _speak(self, chat_id, text: str, recording) -> Reading:
        """Synthesize one reply, however long. Refusals are Reading values, never raises."""
        if self._speaker is None:
            self._speaker = SpokenReply()
        speaker = self._speaker
        # The first probe imports the optional speech stack: off the loop, like the reader.
        refused = await __import__("asyncio").to_thread(speaker.refusal)
        if refused is not None:
            return Reading.of(refused)
        await recording()
        lang = str(get_value("voice", "stt_language", "ro") or "ro")
        return await speaker.speech(text, lang=lang)

    async def _send_speech(self, chat_id, speech: Reading) -> tuple[int, int]:
        """POST the spoken reply; ``(clips Telegram acknowledged, clips there were)``.

        The parts are joined into as few clips as this channel's upload limit allows
        (``audio_container.pack_voice``) and go one after another. The first that is not confirmed is
        the last that is tried, and none is posted again. The last clip says so when more was written
        than is read aloud. Each clip is a voice message; an audio file if it cannot be one.

        G16 (H528): the real container is sniffed from the bytes, not taken from the
        engine's MIME. Ogg/Opus, MP3 and M4A go to ``sendVoice`` as they are; anything
        else is converted to Ogg/Opus with ffmpeg first, and without ffmpeg (or when the
        conversion fails) it is sent with ``sendAudio`` and a one-line caption saying why
        it is not a voice note. A 400 on ``sendVoice`` is retried once as ``sendAudio``, and a 400
        on that as a plain file. The clip carries its length when its bytes say it (H109).
        """
        clips, sent = [], 0
        reply = delivery_ledger.current_outcome()
        try:
            clips, whole = await asyncio.to_thread(audio_container.pack_voice, [part.data for part in speech.parts],
                                                   limit=self.descriptor.max_upload_bytes)
            if clips and (speech.ended or not whole):
                last = clips[-1]
                clips[-1] = dataclasses.replace(last, caption=". ".join(filter(None, (last.caption, REST_IN_TEXT))))
            for clip in clips:
                # A message of its own: its failure is not the text's, and how long the reading took
                # does not count against sending it again. Its id belongs to the answer (/delete).
                outcome, token = delivery_ledger.begin_outcome()
                try:
                    arrived = bool(await self._post_clip(chat_id, clip))
                finally:
                    delivery_ledger.end_outcome(token)
                    if reply is not None:
                        reply.message_ids.extend(outcome.message_ids)
                if not arrived:
                    break
                sent += 1
        except Exception as e:
            logger.warning("Telegram sendVoice failed: %s", type(e).__name__)
        return sent, len(clips)

    async def _read_image(self, attachment) -> Description:
        """Download and describe one photo. Every failure is a Description, not a raise."""
        if self._image_reader is None:
            self._image_reader = InboundImageReader.from_env()
        reader = self._image_reader
        # Ask the gate before spending a download: a deployment with no local
        # vision model must not pull someone's photo onto the host for nothing.
        refused = reader.refusal()
        if refused is not None:
            return refused
        try:
            data = await self._fetch(attachment, reader.max_bytes)
        except MediaTooLarge:
            return Description(False, reason=REASON_TOO_LARGE)
        if not data:
            return Description(False, reason=REASON_DOWNLOAD)
        return await reader(data, caption=attachment.caption)

    async def _get_me(self) -> Optional[dict]:
        try:
            resp = await self.client.get(f"{self.api_base}/getMe")
            resp.raise_for_status()
            return resp.json().get("result")
        except Exception:
            return None

    async def _get_updates(self, timeout: int = 25) -> list:
        # The read timeout must exceed the 25s long-poll, or httpx aborts every
        # idle cycle at the client's 15s default and churns the connection. Let
        # failures propagate — _poll_loop logs and backs off 3s; swallowing them
        # here turned an outage into an unthrottled tight reconnect loop.
        # H100: httpx bounds each read, not the whole answer; the line's deadline bounds that.
        async with self.line.poll(timeout + POLL_GRACE_S + self._connect_timeout_seconds):
            resp = await self.client.get(
                f"{self.api_base}/getUpdates",
                params={"offset": self._offset, "timeout": timeout, "allowed_updates": json.dumps(_UPDATE_KINDS)},
                timeout=httpx.Timeout(15.0, connect=self._connect_timeout_seconds, read=30.0),
            )
        resp.raise_for_status()
        self.line.answered(resp)
        self._note_telegram_clock(resp)
        return resp.json().get("result", [])
