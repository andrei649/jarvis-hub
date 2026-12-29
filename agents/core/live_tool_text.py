"""What a person sees of a tool loop while it runs (H362).

A tool loop asks the model several times. Each round's words are sent as the model writes
them; the rounds are kept apart by an empty line. The loop's reply is still only its last
word, so :meth:`LiveToolText.finish` sends the reply when it is not what was just shown (an
approval notice, a time limit, a model that does not stream) and never sends it twice.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable

logger = logging.getLogger("jarvis.agent_runtime")

_APART = "\n\n"


class LiveToolText:
    def __init__(self, on_token: Callable) -> None:
        self._on_token = on_token
        self._rounds: list[str] = []       # what each round showed
        self._round = ""
        self._space = ""                   # white space no word has followed yet
        self._open = True
        self._error: Exception | None = None
        self._began: Callable[[], None] | None = None

    def next_round(self, began: Callable[[], None] | None = None) -> None:
        """Another request to a model is about to start; *began* is told once it writes."""
        self._began = began
        if self._round:
            self._rounds.append(self._round)
        self._round = self._space = ""

    def shown(self) -> str:
        """The words of the round that is being written, as the reader has them."""
        return self._round

    async def feed(self, text: str) -> None:
        """A backend's ``on_token``. A listener that fails is told nothing more; its error is
        raised by :meth:`finish`, never into the provider call, which did nothing wrong."""
        if not text or not self._open:
            return
        if not self._round:
            text = (self._space + text).lstrip()
            if not text:
                return
        elif not text.strip():             # a round's last line breaks are not worth a frame
            self._space += text
            return
        if self._round:
            piece = self._space + text
            self._round += piece
        else:
            piece = (_APART if self._rounds else "") + text
            self._round = text
            if self._began is not None:
                self._began()
        self._space = ""
        try:
            await self._send(piece)
        except Exception as exc:  # noqa: BLE001 - kept for finish()
            logger.info("a listener of a tool turn failed (%s)", type(exc).__name__)
            self._open, self._error = False, exc

    async def _send(self, piece: str) -> None:
        from .steering import handing_over

        with handing_over():
            emitted = self._on_token(piece)
            if inspect.isawaitable(emitted):
                await emitted

    def close(self) -> None:
        """The loop is over: a request it gave up on can show nothing more."""
        self._open = False

    async def finish(self, reply: str | None) -> None:
        """The loop returned *reply*: show what of it is not on the screen yet."""
        self.close()
        if self._error is not None:
            raise self._error
        self.next_round()
        reply = reply or ""
        if not reply.strip():
            return
        if not self._rounds:
            await self._send(reply)
            return
        rest = self._unseen(reply)
        if rest:
            from .channels.outbound_safety import sanitize_outbound
            from .llm.base import is_backend_failure_reply

            # After other words a failure marker is not recognized as one any more.
            await self._send(_APART + (str(sanitize_outbound(rest)) if is_backend_failure_reply(rest) else rest))

    def _unseen(self, reply: str) -> str:
        """*reply* without a beginning that a round already showed: the loop puts an answer it
        held back before the notice that ended the turn."""
        for shown in map(str.strip, reversed(self._rounds)):
            if reply.strip() == shown:
                return ""
            if reply.startswith(shown + _APART):
                return reply[len(shown + _APART):]
        return reply


__all__ = ["LiveToolText"]
