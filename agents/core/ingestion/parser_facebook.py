"""
parser_facebook.py — Parses Facebook Messenger JSON exports.

Expects directory structure:
  data/facebook/messages/inbox/<conversation>/message_1.json

JSON structure per Facebook DYI export:
  {
    "participants": [{"name": "..."}],
    "messages": [
      {
        "sender_name": "...",
        "timestamp_ms": 1234567890000,
        "content": "...",
        "type": "Generic",
        ...
      }
    ],
    "title": "Conversation title",
    ...
  }
"""

import json
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Generator

from agents.core.security import taint

from .normalizer import NormalizedMessage
from .owner_names import name_key, split_names

logger = logging.getLogger("jarvis.ingestion.facebook")


def _repair(text: str) -> str:
    """Undo Facebook's broken letters: its export writes each byte of the UTF-8 text as a
    character of its own ("\u00c8\u0099" for "ș"). Text that is not such a byte string
    from end to end was right already and stays as it is."""
    try:
        return text.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return text


class FacebookParser:
    def __init__(self, my_name: str | Iterable[str] = ()):
        self.set_owner_names(my_name)

    def set_owner_names(self, owner_names: str | Iterable[str]) -> None:
        self._owner_keys = {name_key(name) for name in split_names(owner_names)}

    def _is_me(self, sender_name: str) -> bool:
        return name_key(sender_name) in self._owner_keys

    def parse_file(self, path: Path) -> list[NormalizedMessage]:
        messages = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, FileNotFoundError, PermissionError) as e:
            logger.warning(f"Failed to parse {path}: {e}")
            return messages

        inbox_name = path.parent.name if path.parent.name != "inbox" else path.parent.parent.name
        title = data.get("title", inbox_name)
        conversation_id = _repair(title) if isinstance(title, str) else title

        for msg in data.get("messages", []):
            # `content` may be absent, JSON null, or a non-string — dict.get's
            # default does not apply to a present-but-null key, so guard the type
            # rather than let one malformed entry abort the whole ingestion run.
            raw = msg.get("content")
            text = _repair(raw).strip() if isinstance(raw, str) else ""
            if not text:
                continue
            if msg.get("type", "Generic") != "Generic":
                continue

            name = msg.get("sender_name")
            sender = _repair(name) if isinstance(name, str) else "Unknown"
            is_me = self._is_me(sender)
            metadata = {
                "type": msg.get("type", "Generic"),
                "photos": len(msg.get("photos", [])),
                "sticker": msg.get("sticker", None) is not None,
            }
            if not is_me:
                # TASK-3/H23.6: another person's message from an external archive
                # export — mark it so any action later built from it escalates
                # through the kernel instead of auto-executing (H23.6). The
                # owner's own messages stay untainted.
                metadata = taint.mark(metadata, source="facebook")
            messages.append(
                NormalizedMessage(
                    source="facebook",
                    conversation_id=conversation_id,
                    sender=sender,
                    is_me=is_me,
                    text=text,
                    timestamp=msg.get("timestamp_ms", 0) / 1000.0,
                    metadata=metadata,
                )
            )

        logger.info(f"FB: {len(messages)} messages from '{conversation_id}'")
        return messages

    def parse_directory(self, inbox_dir: Path) -> Generator[NormalizedMessage, None, None]:
        if not inbox_dir.exists():
            logger.warning(f"FB inbox directory not found: {inbox_dir}")
            return

        for conv_dir in sorted(inbox_dir.iterdir()):
            if not conv_dir.is_dir():
                continue
            # Facebook DYI exports paginate long conversations into
            # message_1.json, message_2.json, … — parse every page, not just the
            # first, or the bulk of high-volume threads is silently dropped.
            for msg_file in sorted(conv_dir.glob("message_*.json")):
                yield from self.parse_file(msg_file)
