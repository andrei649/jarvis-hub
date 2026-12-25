"""live_trial.py — prove on the running bot what the tests prove with a stand-in for Telegram
(H018, H070, H071, H083, H092).

``nerva channels trial telegram`` (and *delivery check* in the Channels panel) sends a few labelled
messages to the owner through the hub's own paths and judges each step by what went over the wire:
the requests this hub made to the Bot API and what Telegram answered (``telegram.wire_log``).

``addressed-send``
    One message by the way ``nerva send`` takes. It passes when one request left, for the chat the
    hub is set to write to, Telegram confirmed it with a message number and named the same chat, and
    the same delivery asked for again made no second request.
``media``
    A picture and a text file named by ``MEDIA:`` lines in a turn of the owner's private chat. It
    passes when each file left once and Telegram confirmed it, when the same turn that names them
    again, or that is handled a second time, uploads nothing, and when a file outside the approved
    folders and a path with ``..`` upload nothing.

``rich``, ``menu``, ``reconnect``, ``pause`` and ``topics`` are in :mod:`.live_trial_steps`. They run only
when they are asked for: ``reconnect`` and ``pause`` cut the bot's line for a while, and four of them wait
for the owner. ``complete`` is true when all seven passed in one run, live. ``voice`` (H071, in
:mod:`.live_trial_voice`) runs only when it is named, because it needs a speech engine for each way.

The report holds the bot's name, counts, digests, message numbers and the end of the chat's number:
no text, path, whole chat number or bot token. ``mode`` is ``live`` only when every answer came over TLS from a
server this computer accepts as api.telegram.org; otherwise it is ``simulated``.

The files are made here, of nothing private, and deleted at the end. Nothing is approved on the way:
with the Action Kernel on a file waits for the owner, so the ``media`` step is skipped and says so.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import shutil
import struct
import tempfile
import time
import zlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..kernel import kernel_enabled
from ..paths import data_path
from . import live_trial_steps, live_trial_voice, outbound, turn_answers
from .line import Watch
from .live_check import Check, HubStops, Trial
from .live_check import confirmed as _confirmed
from .live_check import owner as _owner
from .live_check import unsure as _unsure
from .telegram import WireCall, wire_log

logger = logging.getLogger("jarvis.channels.live_trial")

#: What runs when no step is named: a few messages and files, and nothing for the owner to do.
DEFAULT_STEPS = ("addressed-send", "media")
STEPS = (*DEFAULT_STEPS, "rich", "menu", "reconnect", "pause", "topics")
#: Only by name: no part of the whole check, which a hub without speech can pass.
EXTRA_STEPS = ("voice",)
CHANNELS = ("telegram",)
PASSED, FAILED, SKIPPED = "passed", "failed", "skipped"
#: One at a time: two trials at once would only tell the owner everything twice.
_running = False


class Refused(RuntimeError):
    """The trial did not start; ``code`` is the reason, the text the sentence for the owner."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


async def _addressed(orch: Any, run: str, log: list[WireCall]) -> list[Check]:
    text = ("Nerva delivery check: this is a message to the chat that Nerva writes to on its own. "
            "It must arrive once.")
    target, _reason = outbound.resolve_target(orch, "telegram")
    chat = str(target.kwargs["chat_id"]) if target is not None else ""

    async def send() -> tuple[dict, list[WireCall]]:
        before = len(log)
        answer = await outbound.send_to_target(orch, "telegram", text, source="channels.trial", mirror=False,
                                               key=f"trial-{run}")
        return answer, log[before:]

    first, calls = await send()
    # In a chat that is answered aloud the voice note of the message follows it.
    arrived = _confirmed([call for call in calls if call.method == "sendMessage"])
    facts = {"requests": len(calls), "message_ids": [call.message_id for call in arrived],
             "chat": outbound.ending(chat) if chat else ""}
    if first.get("ok") is not True or len(arrived) != 1 or _unsure(calls):
        return [Check(False, f"The message did not arrive once: {first.get('reason') or 'Telegram did not confirm it'}.",
                      facts)]
    named = {call.chat for call in calls} | {call.answered_chat for call in arrived}
    if named != {chat}:
        return [Check(False, "Telegram's answer does not name the chat the message was sent to.", facts)]
    checks = [Check(True, f"One message arrived, as number {arrived[0].message_id}, in the chat it was addressed to.",
                    facts)]
    again, calls = await send()
    if "receipt" not in again:
        checks.append(Check(False, f"The same delivery could not be asked for again: {again.get('reason')}.",
                            {"requests": len(calls)}))
        return checks
    held = not calls and again["receipt"]["state"] == "already_sent"
    checks.append(Check(held, "The same delivery asked for again was not sent a second time." if held else
                        "The same delivery asked for again was not recognised.", {"requests": len(calls)}))
    return checks


def picture() -> bytes:
    """A small PNG, different every time, of the size Telegram takes as a photo."""
    colours = [secrets.token_bytes(3) for _ in range(4)]
    rows = b"".join(b"\0" + colours[y // 40] * 240 for y in range(160))

    def part(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", 240, 160, 8, 2, 0, 0, 0))
            + part(b"IDAT", zlib.compress(rows)) + part(b"IEND", b""))


@dataclass(frozen=True)
class _Files:
    """What the ``media`` step sends (*wanted*, by digest), and a folder no file may leave from."""

    names: tuple[str, str]
    wanted: dict[str, str]
    outside: Path
    made: tuple[Path, ...]


def _make_files(run: str) -> _Files:
    folder = data_path("outputs")
    folder.mkdir(parents=True, exist_ok=True)
    bodies = {f"delivery-check-{run}.png": picture(),
              f"delivery-check-{run}.txt": f"Nerva delivery check {run}\n".encode()}
    outside = Path(tempfile.mkdtemp(prefix="nerva-delivery-check-"))
    made = tuple(folder / name for name in bodies)
    for path, body in zip(made, bodies.values(), strict=True):
        path.write_bytes(body)
    (outside / f"forbidden-{run}.txt").write_bytes(f"Nerva delivery check {run}: this must not arrive\n".encode())
    return _Files(tuple(bodies), {hashlib.sha256(body).hexdigest(): name for name, body in bodies.items()},
                  outside, made)


def _remove_files(files: _Files) -> None:
    for path in files.made:
        path.unlink(missing_ok=True)
    shutil.rmtree(files.outside, ignore_errors=True)


async def _media(orch: Any, run: str, log: list[WireCall]) -> list[Check] | str:
    if kernel_enabled():
        return ("The Action Kernel is on, so each file waits for your approval and this check cannot send one by "
                "itself. Ask Nerva for a file in the chat, or run this check with the kernel off.")
    owner = await asyncio.to_thread(_owner, orch)
    if isinstance(owner, str):
        return owner
    adapter = orch.channel_manager.get("telegram")
    turn = -secrets.randbits(62) - 1        # Telegram's own update numbers are positive

    async def answer(*replies: str) -> list[list[WireCall]]:
        """One handling of the turn, and what each of its replies put on the wire."""
        sent = []
        # Not kept in the inbox: a check is no part of the conversation.
        with adapter.turn_of(owner, turn) as chat, \
                turn_answers.keeping("telegram", chat, lambda _text, _confirmed: None):
            for text in replies:
                before = len(log)
                await orch.channel_manager.send("telegram", text, chat_id=chat, voice=False)
                sent.append(log[before:])
        return sent

    files = await asyncio.to_thread(_make_files, run)
    lines = "\n".join(f"MEDIA: outputs/{name}" for name in files.names)
    replies = (
        f"Nerva delivery check: a picture and a text file follow. Each must arrive once.\n{lines}",
        f"Nerva delivery check: the same two files are named again. They must not arrive again.\n{lines}",
        "Nerva delivery check: two files that may not leave are named. Both must be refused.\n"
        f"MEDIA: {files.outside / f'forbidden-{run}.txt'}\nMEDIA: outputs/../outputs/{files.names[1]}")
    try:
        first, again, forbidden = await answer(*replies)
        replayed, = await answer(replies[0])
    finally:
        await asyncio.to_thread(_remove_files, files)
    return [_once(files, first, owner.chat), _none(again, 1, "The same files named again in that turn were not uploaded again.",
                                                   "The same files named again in that turn were uploaded again."),
            _none(replayed, 0, "The same turn handled a second time sent nothing.",
                  "The same turn handled a second time uploaded a file."),
            _none(forbidden, 2, "A file outside the approved folders and a path with '..' were refused before any upload.",
                  "A file that may not leave was uploaded.")]


def _once(files: _Files, calls: list[WireCall], chat: str) -> Check:
    uploads = [call for call in calls if call.sha256 is not None and not call.never_left]
    arrived = _confirmed(uploads)
    facts = {"uploads": len(uploads), "files": [
        {"kind": files.wanted.get(call.sha256, "?").rsplit(".", 1)[-1], "method": call.method,
         "message_id": call.message_id, "sha256": call.sha256} for call in arrived]}
    if any(call.chat != chat for call in uploads) or any(call.answered_chat != chat for call in arrived):
        return Check(False, "A file did not go to the owner's chat, or Telegram's answer does not name it.", facts)
    if _unsure(uploads):
        return Check(False, "Telegram did not confirm a file: it may or may not have arrived.", facts)
    if sorted(call.sha256 for call in arrived) != sorted(files.wanted):
        return Check(False, f"Telegram confirmed {len(arrived)} of 2 files, and each was to arrive once.", facts)
    return Check(True, "The picture and the text file arrived once each, with the bytes they have on this computer.", facts)


def _none(calls: list[WireCall], messages: int, held: str, broken: str) -> Check:
    """No upload, and the *messages* that go with it arrived: a line that is down refuses nothing."""
    uploads = sum(call.sha256 is not None for call in calls)
    words = len(_confirmed([call for call in calls if call.method == "sendMessage"]))
    facts = {"uploads": uploads, "messages": words}
    if uploads:
        return Check(False, broken, facts)
    return Check(True, held, facts) if words == messages else Check(
        False, f"Telegram confirmed {words} of the {messages} messages of this check, so it proves nothing.", facts)


_STEPS: dict[str, Callable[[Trial], Awaitable[list[Check] | str]]] = {
    "addressed-send": lambda trial: _addressed(trial.orch, trial.run, trial.log),
    "media": lambda trial: _media(trial.orch, trial.run, trial.log),
    "rich": live_trial_steps.rich,
    "menu": live_trial_steps.menu,
    "reconnect": live_trial_steps.reconnect,
    "pause": live_trial_steps.pause,
    "topics": live_trial_steps.topics,
    "voice": live_trial_voice.voice,
}


def _step(name: str, found: list[Check] | str) -> dict[str, Any]:
    if isinstance(found, str):
        return {"step": name, "status": SKIPPED, "detail": found, "checks": []}
    bad = [check for check in found if not check.ok]
    return {"step": name, "status": FAILED if bad else PASSED, "detail": (bad or found)[0].says,
            "checks": [{"ok": check.ok, "says": check.says, **check.facts} for check in found]}


def _forbidden() -> Refused | None:
    """Why the check may not send now, if it may not."""
    from .. import estop, safe_mode

    if safe_mode.enabled():
        return Refused("safe_mode", "Outbound sends are off in safe mode, and so is this check.")
    if estop.is_engaged():
        return Refused("estop_engaged", "The emergency stop is on. Lift it before this check.")
    return None


async def _run_step(name: str, trial: Trial) -> dict[str, Any]:
    if (why := _forbidden()) is not None:         # switched on while an earlier step ran
        return _step(name, str(why))
    try:
        return _step(name, await _STEPS[name](trial))
    except HubStops:
        detail = "The hub stopped, or the bot was connected anew, while the step waited."
    except Exception as exc:  # noqa: BLE001 (the owner is told; the messages before it are out)
        logger.warning("the delivery check stopped in %s (type=%s)", name, type(exc).__name__)
        detail = f"The step stopped with an error of its own ({type(exc).__name__})."
    return {"step": name, "status": FAILED, "checks": [], "detail": detail}


async def run(orch: Any, channel: str = "telegram", steps: tuple[str, ...] = DEFAULT_STEPS, *,
              topic_chat: int | None = None, topic_id: int | None = None) -> dict[str, Any]:
    """Run *steps* on the connected bot and report. :class:`Refused` when it cannot start.
    *topic_chat* and *topic_id* name the group and the topic of ``topics``."""
    global _running

    manager = getattr(orch, "channel_manager", None)
    adapter = manager.get(channel) if manager is not None else None
    if adapter is None:
        raise Refused("not_connected", f"{channel} is not connected on this hub. Run nerva channels setup {channel} first.")
    if (why := _forbidden()) is not None:
        raise why
    if _running:
        raise Refused("already_running", "A delivery check is running. Wait for its last message.")
    _running = True
    try:
        bot = await adapter._get_me()
        if not isinstance(bot, dict):
            raise Refused("no_answer", "Telegram did not answer who the bot is. nerva channels test telegram says why.")
        token, done, log = secrets.token_hex(4), [], []
        adapter.line.watch = watch = Watch()
        for name in (*STEPS, *EXTRA_STEPS):
            if name not in steps:
                continue
            with wire_log(answers=name not in DEFAULT_STEPS) as calls:
                done.append(await _run_step(name, Trial(orch, adapter, token, calls, watch, topic_chat, topic_id)))
            log += calls
        answers = [call.over_tls for call in log if call.status is not None] + [tls for _at, tls in watch.polls]
        live = bool(answers) and all(answers)
        ok = all(step["status"] == PASSED for step in done)
        return {"ok": ok, "complete": ok and live and set(STEPS) <= set(steps), "channel": channel, "run": token,
                "at": int(time.time()), "mode": "live" if live else "simulated",
                "bot": str(bot.get("username") or ""), "steps": done}
    finally:
        adapter.line.heal()
        adapter.line.watch = None
        _running = False


__all__ = ["CHANNELS", "DEFAULT_STEPS", "EXTRA_STEPS", "FAILED", "PASSED", "Refused", "SKIPPED", "STEPS", "run"]
