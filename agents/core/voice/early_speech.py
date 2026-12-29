"""Say a reply while it is still being written (H527), on the hub's own loudspeaker.

A :class:`SpokenDraft` is to the voice channel what a message edited in place is to Telegram
(``channels/reply_stream.py``): the turn pushes its words as the model writes them, each sentence is
made into sound as soon as it is complete, and the next one is made while the first is heard. The
reply is said once: what the draft has begun nobody else says again.

What is said goes through the same two gates as a whole reply: ``sanitize_outbound`` (no known
secret leaves) and :func:`speech_text.for_speech` (no code, reasoning or markup). A sentence is only
handed on when a space or line break follows it, so an unfinished word is never spoken.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

from ..channels.outbound_safety import is_silence, may_become_silence, sanitize_outbound
from ..channels.send_result import SendResult
from .sentence_stream import SentenceAggregator, split_sentences
from .speech_text import for_speech
from .tts import discard_clip

logger = logging.getLogger("jarvis.voice.early_speech")

#: How often a question looks whether the words before it were heard.
_LOOK_S = 0.05

_CLOSED = re.compile(r"(```|~~~)[\s\S]*?\1|<(think|thinking|reasoning)\b[^>]*>[\s\S]*?</\2\s*>", re.IGNORECASE)
#: A block that has not ended yet, or a tail that may still become the start of one.
_OPEN = re.compile(r"(?:```|~~~|<(?:think|thinking|reasoning)\b[^>]*>)[\s\S]*$|(?:`{1,2}|~{1,2}|<[A-Za-z]{0,9}[^>\s]*)$",
                   re.IGNORECASE)


def _sayable(text: str) -> str:
    """*text* without code and reasoning."""
    return _OPEN.sub("", _CLOSED.sub("\n", text))


def sayable_so_far(text: str) -> str:
    """The part of *text* that can be said whatever comes next: no code or reasoning, whole words."""
    text = _sayable(text)
    end = max(text.rfind(" "), text.rfind("\n"), text.rfind("\t")) + 1
    return text[:end]


class SpokenDraft:
    """One reply said as it is written. *pipeline* is the hub's :class:`~.pipeline.VoicePipeline`; *begun* is
    called before the first sentence."""

    interval = 0.0

    def __init__(self, pipeline: Any, *, begun: Callable[[], None] = lambda: None) -> None:
        self._pipeline = pipeline
        self._begun = begun
        self._text = ""
        self._fed = 0                              # how much of the sayable text the sentences have had
        self._sentences = SentenceAggregator()
        self._to_say: asyncio.Queue[str | None] = asyncio.Queue()
        self._clips: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue(maxsize=1)
        self._tasks: list[asyncio.Task] = []
        self._said: list[str] = []                 # the sentences handed on, as they stand in the reply
        self._heard = 0
        self._due = 0                              # handed on and neither heard nor given up yet
        self.cut = False                           # somebody talked over it, so the rest is not said
        self.finished = False

    @property
    def text(self) -> str:
        return self._text

    @property
    def started(self) -> bool:
        return bool(self._tasks)

    @property
    def being_written(self) -> bool:
        """It has begun to be heard and its text goes on."""
        return self.started and not self.finished

    async def refresh(self, _status: str) -> bool:
        return False                               # a status line is for the eyes

    async def push(self, token: Any) -> None:
        if self.finished or self.cut:
            return
        token = str(token or "")
        self._text += token
        if not token or not re.search(r"\s", token) or (not self.started and may_become_silence(self._text)):
            return
        self._feed(sayable_so_far(self._text))

    def _feed(self, sayable: str) -> None:
        new, self._fed = sayable[self._fed:], max(self._fed, len(sayable))
        for sentence in self._sentences.push(new):
            self._say(sentence)

    def _say(self, sentence: str) -> None:
        self._said.append(sentence)
        words = sanitize_outbound(sentence)
        if not for_speech(words):
            return
        if not self._tasks:
            self._begun()
            self._tasks = [asyncio.create_task(self._make(), name="spoken-draft-make"),
                           asyncio.create_task(self._play(), name="spoken-draft-play")]
        self._due += 1
        self._to_say.put_nowait(words)

    async def _make(self) -> None:
        """One clip ahead of what is heard."""
        while (words := await self._to_say.get()) is not None and not self.cut:
            try:
                clip = await self._pipeline.tts.speak(words)
            except Exception as exc:
                logger.warning("a sentence of the reply could not be spoken (%s)", type(exc).__name__)
                self._due -= 1
                continue
            if clip:
                await self._clips.put((clip, words))
            else:
                self._due -= 1
        await self._clips.put(None)

    async def _play(self) -> None:
        with self._pipeline.replying():
            while (made := await self._clips.get()) is not None:
                clip, words = made
                if self.cut:
                    discard_clip(clip)
                elif await self._pipeline.say(clip, words):
                    self._heard += 1
                else:
                    self._heard += 1
                    self.cut = True
                    self._to_say.put_nowait(None)
                self._due -= 1

    async def catch_up(self) -> None:
        """Say all that is written so far, an unfinished sentence included, and wait until it was heard: the
        turn stops writing here to ask something."""
        if self.finished or self.cut or (not self.started and may_become_silence(self._text)):
            return
        self._feed(_sayable(self._text))
        for sentence in self._sentences.flush():
            self._say(sentence)
        while self._due > 0 and not (self.cut or self.finished or any(task.done() for task in self._tasks)):
            await asyncio.sleep(_LOOK_S)

    def _rest(self, final: str) -> list[str]:
        """The sentences that have not been handed on yet. The *final* text of a turn with tools is only
        the last of what was written (``live_tool_text``). It can also have changed since it was
        streamed: when nothing of what was said last begins it, all of it is said."""
        written = _sayable(self._text)
        if written.rstrip().endswith(final.strip()):
            return [*self._sentences.push(written[self._fed:]), *self._sentences.flush()]
        for first in range(len(self._said)):
            at = 0
            for sentence in self._said[first:]:
                found = final.find(sentence, at)
                if found < 0:
                    break
                at = found + len(sentence)
            else:
                return split_sentences(final[at:])
        return split_sentences(final)

    async def finish(self, final: Any) -> SendResult:
        """Say what is left of *final* and wait until all of it was heard, or somebody talked over it."""
        if self.finished:
            return SendResult.sent()
        self.finished = True
        if not self.cut and not is_silence(final):
            for sentence in self._rest(_sayable(str(final or ""))):
                self._say(sentence)
        self._to_say.put_nowait(None)
        try:
            await asyncio.gather(*self._tasks)
        finally:
            self._stop()
        return SendResult.sent() if self._heard else SendResult.failed("unknown", "speech_failed")

    def abandon(self) -> None:
        """The turn ended without a final text."""
        if not self.finished:
            self.finished = True
            self._stop()

    def _stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        while not self._clips.empty():
            if made := self._clips.get_nowait():
                discard_clip(made[0])


__all__ = ["SpokenDraft", "sayable_so_far"]
