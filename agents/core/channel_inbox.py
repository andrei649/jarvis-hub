"""Bounded inbox store for live channel messages.

Only channels with a governed reply transport are admitted to the inbox.
"""

from __future__ import annotations

import hashlib
import time
from collections import Counter
from pathlib import Path
from typing import Any

# Absolute: the hub imports this module as ``core.channel_inbox`` too, and there is one catalog.
from agents.core.channels.catalog import packaged
from agents.core.channels.descriptor import REPLY_KIND
from agents.core.paths import data_path

from .persistence import JsonStore

DEFAULT_PATH = data_path("channel_inbox.json")
SUPPORTED_INBOX_CHANNELS = frozenset({"telegram", "web"})
_MAX_TEXT = 16_000          # Telegram sends up to 4096 at once, and quick pieces are joined
_OLD_MAX_TEXT = 4_000       # the cut before `truncated` was recorded
_PREVIEW = 240
_ROWS_PER_MESSAGE = 4       # the most rows stored, answers included, per message allowed
_REPLY_KEYS = {
    "telegram": ("chat_id",),
    "web": ("client_id",),
}


def takes_replies(channel: str) -> bool:
    """Whether a message of *channel* can be answered from the inbox: a shipped channel with a
    governed reply, or a package's that declares ``channel.reply`` and is on (H091)."""
    if channel in SUPPORTED_INBOX_CHANNELS:
        return True
    descriptor = packaged(channel)
    return descriptor is not None and REPLY_KIND in descriptor.send_kinds


def _reply_keys(channel: str) -> tuple[str, ...]:
    return _REPLY_KEYS.get(channel) or (("chat_id",) if packaged(channel) is not None else ())


class ChannelInboxStore(JsonStore):
    """*max_messages* counts what people wrote, to Nerva or from the page; what Nerva
    sent since the oldest of those comes on top (three for each on average), so storing it
    pushes no one's words out. When that is too much, the thread with the most of it loses
    its oldest."""

    def __init__(self, path: str | Path | None = DEFAULT_PATH, *,
                 max_messages: int = 500) -> None:
        self.max_messages = max(1, int(max_messages))
        super().__init__(path)

    def _serialize(self):
        return {"messages": self._messages}

    def _deserialize(self, raw) -> None:
        if isinstance(raw, dict):
            messages = raw.get("messages", [])
        elif isinstance(raw, list):
            messages = raw
        else:
            messages = []
        self._messages = self._kept([self._public(m) for m in messages if isinstance(m, dict)])

    def _kept(self, messages: list[dict]) -> list[dict]:
        people = 0
        start = 0
        for index in range(len(messages) - 1, -1, -1):
            people += not messages[index].get("automatic")
            if people == self.max_messages:
                start = index
                break
        kept = messages[start:]
        while len(kept) > _ROWS_PER_MESSAGE * self.max_messages:
            told = Counter(m["thread_id"] for m in kept if m.get("automatic"))
            busiest = told.most_common(1)[0][0]
            kept.pop(next(i for i, m in enumerate(kept) if m.get("automatic") and m["thread_id"] == busiest))
        return kept

    def record_inbound(self, channel: str, text: str, *, sender: str = "",
                       metadata: dict | None = None, now: float | None = None) -> dict | None:
        channel = (channel or "").strip().lower()
        if not takes_replies(channel):
            return None
        return self._record(
            channel,
            text,
            direction="in",
            sender=sender,
            metadata=metadata,
            now=now,
        )

    def record_outbound(self, channel: str, text: str, *, thread_id: str,
                        reply_to: str = "", metadata: dict | None = None,
                        now: float | None = None, message_id: str | None = None,
                        automatic: bool = False, unconfirmed: bool = False) -> dict | None:
        """Record a reply that was sent. *message_id* names it once (H081: a governed
        reply keyed to its task): recording the same id again adds nothing and only
        writes the inbox again, in case the earlier write failed. *automatic*: Nerva
        answered in the chat by itself, so the thread still waits for a person.
        *unconfirmed*: the channel did not confirm it, so it may not have arrived."""
        channel = (channel or "").strip().lower()
        if not takes_replies(channel):
            return None
        return self._record(
            channel,
            text,
            direction="out",
            sender="jarvis",
            metadata=metadata,
            now=now,
            thread_id=thread_id,
            reply_to=reply_to,
            message_id=message_id,
            automatic=automatic,
            unconfirmed=unconfirmed,
        )

    def _last_written(self, channel: str, target: str) -> dict | None:
        """The last message somebody wrote in the direct chat *target*."""
        key = next(iter(_reply_keys(channel)), "")
        if not key or str(target).startswith("-"):
            return None
        with self._lock:
            return next((m for m in reversed(self._messages) if m["channel"] == channel
                         and m["direction"] == "in" and str(m["reply"].get(key, "")) == str(target)), None)

    def thread_of_chat(self, channel: str, target: str) -> dict | None:
        """The thread of the direct chat *target*, or None when nobody wrote there."""
        wrote = self._last_written(channel, target)
        return None if wrote is None else self.thread(wrote["thread_id"])

    def record_to_chat(self, channel: str, target: str, text: str, *,
                       unconfirmed: bool = False) -> dict | None:
        """Record what Nerva sent to a direct chat without answering a message of it (a
        reminder, a background reply), in the thread of the person who writes there. A chat
        nobody wrote from has no thread, and a group's message belongs to no one's."""
        wrote = self._last_written(channel, target)
        if wrote is None:
            return None
        return self.record_outbound(channel, text, thread_id=wrote["thread_id"], metadata=wrote["reply"],
                                    automatic=True, unconfirmed=unconfirmed)

    def get_message(self, message_id: str) -> dict | None:
        with self._lock:
            for message in self._messages:
                if message.get("id") == message_id:
                    return dict(message)
        return None

    def messages(self, thread_id: str, *, limit: int = 50) -> list[dict]:
        n = max(1, int(limit or 50))
        with self._lock:
            items = [dict(m) for m in self._messages if m.get("thread_id") == thread_id]
        return items[-n:]

    def threads(self, *, limit: int = 50) -> list[dict]:
        n = max(1, int(limit or 50))
        grouped: dict[str, dict] = {}
        answered: dict[str, dict] = {}      # Nerva's newest automatic answer in each thread
        with self._lock:
            for message in self._messages:
                tid = message["thread_id"]
                row = grouped.setdefault(tid, {
                    "id": tid,
                    "thread_id": tid,
                    "channel": message["channel"],
                    "sender": "",
                    "from": message["channel"],
                    "subj": f"{message['channel']} thread",
                    "preview": "",
                    "ts": 0.0,
                    "count": 0,
                    "unread": False,
                    "reply": {},
                    "last_message_id": "",
                    "newest_id": "",
                })
                row["count"] += 1
                row["newest_id"] = message.get("id", "")
                if message.get("direction") == "in" and message.get("sender") and not row["sender"]:
                    row["sender"] = row["from"] = message["sender"]
                if message.get("automatic"):
                    answered[tid] = message
                elif message["ts"] >= row["ts"]:
                    self._roll_up(row, message)
        for tid, message in answered.items():
            if not grouped[tid]["last_message_id"]:     # the messages it answered are gone
                self._roll_up(grouped[tid], message)
        rows = sorted(grouped.values(), key=lambda r: r["ts"], reverse=True)
        return rows[:n]

    @staticmethod
    def _roll_up(row: dict, message: dict) -> None:
        row.update({
            "preview": message.get("preview", ""),
            "ts": message["ts"],
            "unread": message.get("direction") == "in",
            "reply": dict(message.get("reply") or row.get("reply") or {}),
            "last_message_id": message.get("id", ""),
        })

    def thread(self, thread_id: str) -> dict | None:
        return next((t for t in self.threads(limit=len(self._messages))
                     if t["thread_id"] == thread_id), None)

    def stats(self) -> dict:
        """Inbox roll-up. `channels` is the supported VOCABULARY; `active_channels` and
        `by_channel` are what is actually stored.

        Those used to be one field: `channels` returned sorted(SUPPORTED_INBOX_CHANNELS), a
        module constant identical on every install. It looked like an answer to "which
        channels have traffic" and was not one — a box with traffic and a box with none
        rendered the same words. The vocabulary is still worth
        publishing, so it keeps its key; the measurement is a separate field, and a
        supported-but-silent channel is ABSENT from it rather than reported as a zero.
        """
        threads = self.threads(limit=len(self._messages))
        by_channel: dict[str, int] = {}
        for m in self._messages:
            ch = str(m.get("channel") or "")
            if ch:
                by_channel[ch] = by_channel.get(ch, 0) + 1
        return {
            "enabled": True,
            "channels": sorted(SUPPORTED_INBOX_CHANNELS),
            "active_channels": sorted(by_channel),
            "by_channel": dict(sorted(by_channel.items())),
            "threads": len(threads),
            "messages": len(self._messages),
            "max_messages": self.max_messages,
        }

    def _record(self, channel: str, text: str, *, direction: str, sender: str = "",
                metadata: dict | None = None, now: float | None = None,
                thread_id: str = "", reply_to: str = "", message_id: str | None = None,
                automatic: bool = False, unconfirmed: bool = False) -> dict:
        ts = time.time() if now is None else float(now)
        clean_text = str(text or "")[:_MAX_TEXT]
        reply = _reply_metadata(channel, metadata or {})
        sender = str(sender or _sender_from_metadata(channel, metadata or ""))
        thread_id = thread_id or _thread_id(channel, sender, reply)
        named = isinstance(message_id, str) and bool(message_id)
        if not named:
            message_id = _message_id(channel, thread_id, direction, clean_text, ts)
        taint_fields = _taint_metadata(metadata or {})
        if direction == "in" and isinstance(metadata, dict):
            # H120: the provider's id for this message (adapter-supplied), so a
            # redelivery of it can be recognised by the reply queue.
            taint_fields["provider_id"] = metadata.get("provider_id")
            taint_fields["hook"] = metadata.get("hook")
        rec = self._public({
            "id": message_id,
            "thread_id": thread_id,
            "channel": channel,
            "direction": direction,
            "sender": sender,
            "text": clean_text,
            "truncated": len(str(text or "")) > _MAX_TEXT,
            "preview": clean_text[:_PREVIEW],
            "reply": reply,
            "reply_to": reply_to,
            "ts": ts,
            "automatic": automatic,
            "unconfirmed": unconfirmed,
            "answers_kept": True,
            **taint_fields,
        })
        with self._lock:
            existing = next((m for m in self._messages if m.get("id") == message_id),
                            None) if named else None
            if existing is None:
                self._messages.append(rec)
                self._messages = self._kept(self._messages)
            self._save()
        return dict(existing if existing is not None else rec)

    @staticmethod
    def _public(message: dict) -> dict:
        text = str(message.get("text", ""))
        out = {
            "id": str(message.get("id", "")),
            "thread_id": str(message.get("thread_id", "")),
            "channel": str(message.get("channel", "")),
            "direction": str(message.get("direction", "")),
            "sender": str(message.get("sender", "")),
            "text": text[:_MAX_TEXT],
            # A row without the mark was stored under the old cut: at that length, it was cut.
            "truncated": bool(message.get("truncated", len(text) >= _OLD_MAX_TEXT)),
            "preview": str(message.get("preview", ""))[:_PREVIEW],
            "reply": dict(message.get("reply") or {}),
            "reply_to": str(message.get("reply_to", "")),
            "ts": float(message.get("ts") or 0.0),
            "automatic": bool(message.get("automatic")),
            "unconfirmed": bool(message.get("unconfirmed")),
            # False on a row from before Nerva's answers were stored: one may be missing.
            "answers_kept": bool(message.get("answers_kept")),
            "tainted": bool(message.get("tainted")),
            "taint_source": str(message.get("taint_source", "")),
            "injection_flags": _injection_flags(message.get("injection_flags")),
        }
        provider_id = _provider_id(message.get("provider_id"))
        if provider_id and out["direction"] == "in":
            out["provider_id"] = provider_id
        hook = _hook_note(message.get("hook"))
        if hook is not None and out["direction"] == "in":
            out["hook"] = hook
        return out


def _hook_note(value: Any) -> dict | None:
    """H080: what a hook of the owner's made of this message: ``did`` (``dropped``, ``failed`` when a hook
    that had to look at it could not, or ``rewritten``), ``by`` whom, and the words that went on instead."""
    if not isinstance(value, dict) or value.get("did") not in ("dropped", "failed", "rewritten"):
        return None
    return {"did": value["did"], "by": str(value.get("by") or "")[:80], "text": str(value.get("text") or "")[:_MAX_TEXT]}


def _reply_metadata(channel: str, metadata: dict[str, Any]) -> dict:
    out = {}
    for key in _reply_keys(channel):
        value = metadata.get(key)
        if isinstance(value, (str, int)) and str(value):
            out[key] = value
    return out


def _sender_from_metadata(channel: str, metadata: dict | str) -> str:
    if not isinstance(metadata, dict):
        return ""
    for key in ("sender", "sender_id", "user_id", "client_id", "chat_id"):
        value = metadata.get(key)
        if isinstance(value, (str, int)) and str(value):
            return str(value)
    return channel


def _provider_id(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 300 or not value.isprintable():
        return ""
    return value


def _taint_metadata(metadata: dict) -> dict:
    if not isinstance(metadata, dict):
        return {"tainted": False, "taint_source": "", "injection_flags": []}
    return {
        "tainted": bool(metadata.get("tainted")),
        "taint_source": str(metadata.get("taint_source", "")),
        "injection_flags": _injection_flags(metadata.get("injection_flags")),
    }


def _injection_flags(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if isinstance(item, str)][:20]


def _thread_id(channel: str, sender: str, reply: dict) -> str:
    stable = sender or reply.get("chat_id") or reply.get("client_id") or "unknown"
    digest = hashlib.sha256(f"{channel}:{stable}".encode()).hexdigest()[:12]
    return f"{channel}:{digest}"


def _message_id(channel: str, thread_id: str, direction: str, text: str, ts: float) -> str:
    digest = hashlib.sha256(
        f"{channel}:{thread_id}:{direction}:{ts}:{text}".encode(),
    ).hexdigest()
    return digest[:16]
