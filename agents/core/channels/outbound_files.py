"""H480 — the files a script sends with ``send_to_target`` (``nerva send --attach``).

Every gate stands in front of the first byte, and one file that may not leave holds back the
whole message, words included, so a script never has to undo half of it:

* **Who.** Only the owner's private chat gets a file, whatever name addressed it: in a group
  every member would receive it.
* **What.** ``media_delivery`` judges each path and reads the file once. What was judged is
  what is sent, also when the file changes meanwhile.
* **The Action Kernel**, when it is on, decides each file as ``channel_send``. One it leaves to
  the owner becomes the same request a chat reply's file becomes (H107), and the approval sends it.

A refusal names the file by its place in the request, never by its path.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from . import media_delivery

logger = logging.getLogger("jarvis.channels.outbound_files")


@dataclass
class Files:
    """The files of one message that passed every gate, each with its place in the request."""

    grants: list[tuple[int, media_delivery.DeliverableFile]] = field(default_factory=list)
    #: Left to the owner: the file and the path it was named by.
    asks: list[tuple[int, media_delivery.DeliverableFile, str]] = field(default_factory=list)
    #: The approval requests made for :attr:`asks`.
    waiting: list[int] = field(default_factory=list)


def recipient_problem(adapter: Any, channel: str, kwargs: dict[str, Any], shown: str = "") -> str:
    """Why this destination takes no file, or "" when it does. *shown* is how it was addressed."""
    if getattr(getattr(adapter, "descriptor", None), "supports_media", False) is not True:
        return f"{channel} carries no files"
    chat, owners = kwargs.get("chat_id"), getattr(adapter, "is_owner_chat", None)
    try:
        if type(chat) is int and chat > 0 and callable(owners) and owners(chat) is True:
            return ""
    except Exception:
        logger.warning("whose chat %s would reach cannot be read; no file goes there", channel, exc_info=True)
        return "whose chat this is cannot be read now, and files go only to your own"
    return (f"files go only to your own private chat with the bot, and {shown or channel} is another chat. "
            "Send /channels name me to the bot in that private chat, then address '#me'")


async def prepare(adapter: Any, paths: Sequence[str], chat_id: int) -> tuple[Files | None, str]:
    """``(files, "")`` when every one of *paths* may leave, ``(None, reason)`` when one may not."""
    paths = list(dict.fromkeys(paths))
    if len(paths) > media_delivery.MAX_FILES_PER_REPLY:
        return None, f"at most {media_delivery.MAX_FILES_PER_REPLY} files go with one message"
    items = []
    for index, path in enumerate(paths, start=1):
        item = await adapter.checked_file(path)
        if isinstance(item, media_delivery.Refusal):
            hint = ("; save it in outputs/ in the hub's data folder, or list its folder in "
                    f"NERVA_{media_delivery.DIRS_ENV.removeprefix('JARVIS_')}"
                    if item.reason == media_delivery.REASON_OUTSIDE else "")
            return None, f"attachment {index} was not sent: {item.text}{hint}"
        items.append((index, item, path))
    files = Files()
    for index, item, path in items:
        verdict, why = adapter.file_verdict(chat_id, item, kind="channel_send",
                                            title=f"Send {item.name} to the owner's Telegram chat")
        if verdict == "grant":
            files.grants.append((index, item))
        elif verdict == "queue":
            files.asks.append((index, item, path))
        else:
            return None, f"attachment {index} was not sent: {why}"
    return files, ""


def ask(adapter: Any, files: Files, kwargs: dict[str, Any]) -> str:
    """Make a request for each file the kernel left to the owner; why one could not be, or ""."""
    for index, item, path in files.asks:
        queued = adapter.request_file(kwargs["chat_id"], item, path, topic=kwargs.get("message_thread_id"))
        task_id = queued.get("task_id") if queued.get("ok") else None
        if type(task_id) is int:
            files.waiting.append(task_id)
            continue
        why = ("it needs your approval, which is asked for in the conversation with the bot, and there is none yet: "
               "write to the bot once, then send this again" if queued.get("reason") == "unknown_thread"
               else "it needs your approval, and the request could not be saved")
        return f"attachment {index} was not sent: {why}"
    return ""


async def deliver(manager: Any, channel: str, files: Files,
                  kwargs: dict[str, Any]) -> tuple[list[media_delivery.DeliverableFile], list[str]]:
    """Send the granted files in order: those that arrived, and a sentence for each that did not."""
    sent, problems = [], []
    # A key, because a file leaves only with a receipt; a new one, because the same file sent
    # by the next run of the script is a new message.
    run = uuid.uuid4().hex
    for index, item in files.grants:
        try:
            problem = await manager.send_file(channel, item, f"attachment {index}", chat_id=kwargs["chat_id"],
                                              message_thread_id=kwargs.get("message_thread_id"),
                                              delivery_key=f"send-file:{run}:{index}")
        except Exception as exc:        # the files before it did arrive, and that must be told
            logger.warning("A file could not be sent on %s (type=%s)", channel, type(exc).__name__)
            problem = f"attachment {index} may not have arrived: {channel} raised {type(exc).__name__}"
        if problem:
            problems.append(problem)
        else:
            sent.append(item)
    return sent, problems


def facts(items: Sequence[media_delivery.DeliverableFile]) -> list[dict[str, Any]]:
    """What the audit record keeps of *items*: no name and no path."""
    return [{"mime": item.mime, "bytes": len(item.data), "sha256": item.sha256} for item in items]


def lines(items: Sequence[media_delivery.DeliverableFile]) -> list[str]:
    """What the chat's own conversation keeps of *items*."""
    return [f"File: {item.name} ({item.mime}, {len(item.data):,} bytes)" for item in items]


__all__ = ["Files", "ask", "deliver", "facts", "lines", "prepare", "recipient_problem"]
