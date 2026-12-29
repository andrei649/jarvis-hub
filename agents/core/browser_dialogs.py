"""The native dialogs of the hub's own browser: alert, confirm, prompt and "leave this page?" (H306).

A page that opens one stands still until it is answered, and so does every call that reaches into it.
:class:`DialogWatch` gives each call a way out (:meth:`DialogWatch.until_dialog`) and holds the dialog for a
``dialog`` step. That step names the kind and the exact words it answers, so the card of the plan shows them,
and only a dialog with these words is answered.

An ``alert`` leaves nothing to decide: it is closed at once and noted. So is any other dialog of a run that
has no ``dialog`` step for it, with Cancel, or with "leave" for a page the run goes away from. A session holds
the dialog instead, because its next approved plan can still answer.
"""
from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Coroutine
from dataclasses import dataclass, field

KINDS = frozenset({'confirm', 'prompt', 'beforeunload'})
ANSWERS = frozenset({'accept', 'dismiss'})
#: Words of a dialog that are shown and compared. A longer one can only be dismissed.
MAX_MESSAGE = 1_000
MAX_TEXT = 1_000
#: Dialogs closed without a question that one step reports; the rest is counted.
MAX_NOTED = 4
MAX_NOTED_MESSAGE = 200
#: How long a ``dialog`` step waits for a dialog that its page is about to open.
OPEN_SECONDS = 3.0
#: How long it then waits for the click or the page load that the dialog had stopped.
SETTLE_SECONDS = 10.0

DETAILS = {
    'browser_dialog_open': (
        'The page stands still behind a dialog, so no other step can be done now. A snapshot reads the dialog. To '
        'answer it, ask for a plan with the step "dialog": its "kind" and exact "message", and "answer" accept '
        'or dismiss (a prompt also takes "text").'),
    'browser_dialog_changed': (
        'The open dialog does not say what the plan expects, so it was not answered. A snapshot reads it.'),
    'browser_dialog_too_long': (
        'The words of this dialog are longer than a card can show, so it can only be answered with "dismiss".'),
    'browser_no_dialog': 'No dialog is open on the page, so nothing was answered.',
}


class DialogOpened(Exception):
    """A dialog stopped a call into the page; *started* is False when it was open before the call."""

    def __init__(self, started: bool) -> None:
        super().__init__('browser_dialog_open')
        self.started = started


class DialogRefused(Exception):
    """A ``dialog`` step that answered nothing; the text is a key of :data:`DETAILS`."""


def valid_step(step: dict) -> bool:
    """The words of a ``dialog`` step; its keys are checked by the plan."""
    return (step['kind'] in KINDS and step['answer'] in ANSWERS
            and type(step['message']) is str and len(step['message']) <= MAX_MESSAGE
            and ('text' not in step or (step['kind'] == 'prompt' and step['answer'] == 'accept'
                                        and type(step['text']) is str and len(step['text']) <= MAX_TEXT)))


@dataclass
class OpenDialog:
    number: int
    kind: str
    message: str
    offered: str
    dialog: object = field(repr=False)

    def view(self) -> dict:
        """What the agent and the owner are told. The words are the page's, so untrusted."""
        cut = len(self.message) > MAX_MESSAGE
        return {'kind': self.kind, 'message': self.message[:MAX_MESSAGE], 'untrusted': True,
                **({'offered_text': self.offered[:MAX_NOTED_MESSAGE]} if self.offered else {}),
                **({'message_truncated': True} if cut else {})}

    def fits(self, step: dict) -> str:
        """'' when *step* answers this dialog, else why not."""
        if step['kind'] != self.kind or step['message'] != self.message[:MAX_MESSAGE]:
            return 'browser_dialog_changed'
        if len(self.message) > MAX_MESSAGE and step['answer'] != 'dismiss':
            return 'browser_dialog_too_long'
        return ''


class DialogWatch:
    """The dialogs of one page, and the one call each of them can stop."""

    def __init__(self) -> None:
        #: Whether somebody can still answer. False closes every dialog as it comes.
        self.hold = False
        self.open: OpenDialog | None = None
        #: The number of the dialog the approval was given for, until it is answered; None when the card was
        #: made before any was open. Its yes neither waits for a later dialog nor fits one.
        self.approved: int | None = None
        self._opened = asyncio.Event()
        self._number = 0
        self._stopped: asyncio.Task | None = None
        self._closing: set[asyncio.Task] = set()
        self._noted: list[dict] = []
        self._more = 0

    # ── what the page opens ──────────────────────────────────────────────────

    def on_dialog(self, dialog) -> None:
        """Playwright's ``dialog`` event. Whoever listens has to answer, or the page never goes on."""
        kind = str(dialog.type)
        self._number += 1
        if self.hold and self.open is None and kind in KINDS:
            self.open = OpenDialog(self._number, kind, str(dialog.message or ''), str(dialog.default_value or ''), dialog)
            self._opened.set()
            return
        leave = kind in {'alert', 'beforeunload'}
        if len(self._noted) < MAX_NOTED:
            self._noted.append({'kind': kind[:16], 'message': str(dialog.message or '')[:MAX_NOTED_MESSAGE],
                                'answer': 'accept' if leave else 'dismiss', 'untrusted': True})
        else:
            self._more += 1
        task = asyncio.ensure_future(_quietly(dialog.accept() if leave else dialog.dismiss()))
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    def take_noted(self) -> dict:
        """The dialogs closed without a question since the last call, for the step they came in."""
        noted, more, self._noted, self._more = self._noted, self._more, [], 0
        return {**({'dialogs_closed': noted} if noted else {}), **({'more_dialogs_closed': more} if more else {})}

    # ── the calls into the page ──────────────────────────────────────────────

    async def until_dialog(self, call: Coroutine, *, keep: bool = False, limit: float | None = None):
        """The answer of *call*, or :class:`DialogOpened`. With *keep* the call is not taken back: the click
        or the page load goes on once the dialog is answered. *limit* is in seconds, without a dialog."""
        if self.open is not None:
            call.close()
            raise DialogOpened(False)
        task = asyncio.ensure_future(call)
        opened = asyncio.ensure_future(self._opened.wait())
        try:
            await asyncio.wait({task, opened}, timeout=limit, return_when=asyncio.FIRST_COMPLETED)
            if task.done():
                return task.result()
            if not opened.done():
                raise TimeoutError
            if keep:
                self._stopped, task = task, None
            raise DialogOpened(True)
        finally:
            opened.cancel()
            if task is not None and not task.done():
                task.cancel()
                task.add_done_callback(_read_outcome)

    async def answer(self, step: dict) -> str:
        """Give the approved answer and let the page finish what the dialog had stopped. Returns how that step
        ended: ``finished``, ``failed``, ``waiting`` behind a second dialog, or '' when none was stopped."""
        if self.open is None and self.approved is None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._opened.wait(), OPEN_SECONDS)
        found = self.open
        refused = found.fits(step) if found is not None else 'browser_no_dialog'
        if not refused and self.approved not in (None, found.number):
            refused = 'browser_dialog_changed'
        if refused:
            raise DialogRefused(refused)
        self.open = self.approved = None
        self._opened.clear()
        try:
            if step['answer'] == 'accept':
                await found.dialog.accept(*([step['text']] if 'text' in step else []))
            else:
                await found.dialog.dismiss()
        except Exception:
            raise DialogRefused('browser_no_dialog') from None      # it went away with its page
        stopped, self._stopped = self._stopped, None
        if stopped is None:
            return ''
        opened = asyncio.ensure_future(self._opened.wait())
        try:
            await asyncio.wait({stopped, opened}, timeout=SETTLE_SECONDS, return_when=asyncio.FIRST_COMPLETED)
        finally:
            opened.cancel()
            if not stopped.done():
                self._stopped = stopped
        if stopped.done():
            return 'failed' if stopped.cancelled() or stopped.exception() is not None else 'finished'
        if self.open is None:
            raise TimeoutError          # it may still act later, so the browser has to be closed
        return 'waiting'

    def forget(self) -> None:
        """The browser is gone, and what was open in it."""
        if self._stopped is not None:
            self._stopped.cancel()
            self._stopped.add_done_callback(_read_outcome)
        self._stopped = self.open = None
        self._opened.clear()


async def _quietly(answer: Awaitable) -> None:
    with contextlib.suppress(Exception):        # the page went away with its dialog
        await answer


def _read_outcome(task: asyncio.Task) -> None:
    """Nobody waits for a call that was taken back; its error is not worth a line in the log."""
    if not task.cancelled():
        task.exception()
