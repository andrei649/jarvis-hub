"""descriptor.py — what a channel can actually do (Hermes absorption 4a).

The channel contract was a four-method ABC with no capability information at all: the
length cap, the markup dialect, whether a message can be edited — every such fact lived as
a hardcoded constant somewhere else or nowhere. Every per-channel feature (rendering,
chunking, streaming edits, media) blocks on a channel being able to *declare* what it
supports, so the declaration comes first and is deliberately small.

A descriptor is data, not behaviour: the renderer reads ``dialect`` and
``max_message_length``, the base class reads ``supports_typing``, the manager reads
``send_kinds`` and ``target_keys``; nothing here sends anything. The descriptors of the
channels Nerva ships are in :mod:`.catalog`.
"""

from __future__ import annotations

from dataclasses import dataclass

DIALECT_PLAIN = "plain"
DIALECT_TELEGRAM_HTML = "telegram_html"
#: CommonMark-ish markup the channel renders itself: passed through, only chunked.
DIALECT_MARKDOWN = "markdown"
DIALECTS: tuple[str, ...] = (DIALECT_PLAIN, DIALECT_TELEGRAM_HTML, DIALECT_MARKDOWN)

#: H090: the governed action an outbound message is. ``channel.send`` is a message of a turn or a
#: notice to the owner; ``channel.reply`` is an approved reply into a conversation.
SEND_KIND = "channel.send"
REPLY_KIND = "channel.reply"
SEND_KINDS: tuple[str, ...] = (SEND_KIND, REPLY_KIND)

#: H111: the inbound rules a channel can be held to (:mod:`.inbound_policy`). A channel whose
#: messages name no sender, or that has no rooms, does not take the rules that need one.
INBOUND_RULES: tuple[str, ...] = ("sender", "group", "mention", "schedule")


@dataclass(frozen=True)
class ChannelDescriptor:
    """Static capabilities of one channel adapter."""

    #: Markup the channel can display; one of :data:`DIALECTS`.
    dialect: str = DIALECT_PLAIN
    #: Longest single message the channel accepts (visible characters); None = no cap.
    max_message_length: int | None = None
    #: Largest file the channel takes in one message, in bytes; None = no file goes there.
    max_upload_bytes: int | None = None
    #: Can a sent message be edited in place (streaming replies need it)?
    supports_edit: bool = False
    #: Is a reply heard instead of read? Then it is said sentence by sentence as it is written
    #: (``begin_stream`` supplies what says it), and nothing said is ever changed.
    speaks: bool = False
    #: Does everything sent stay as it was sent? Then a line about work in progress is one more
    #: message for good, so only the answer goes there (:mod:`.profile`).
    permanent_messages: bool = True
    #: Can the channel carry images / files *outbound*?
    supports_media: bool = False
    #: Kinds of inbound non-text item the adapter recognises — enough to answer
    #: the sender about, never enough to claim it was read.
    #: Empty means the adapter still drops anything that is not text.
    recognises_media: tuple[str, ...] = ()
    #: Kinds the adapter can actually turn into model input. A subset of
    #: `recognises_media`, enforced below, because reading something the adapter
    #: does not even recognise is not a state that can exist. Being listed here
    #: is a statement about the pipeline, not a promise about one message: a
    #: read can still fail (no local vision model, a refused download) and the
    #: sender is told so.
    reads_media: tuple[str, ...] = ()
    #: Does the channel have threads / topics a reply can be addressed to?
    supports_threads: bool = False
    #: Can the channel show that an answer is being worked on? (``ChannelAdapter.typing``)
    supports_typing: bool = False
    #: Can the channel put a sign on a person's own message? (:mod:`.turn_sign`)
    supports_reactions: bool = False
    #: Can the channel take back a message it sent? (``ChannelAdapter.delete_message``)
    supports_delete: bool = False
    #: The governed kinds (:data:`SEND_KINDS`) this channel sends under. Empty: it cannot be
    #: registered (``ChannelManager.register``), so nothing reaches a transport undeclared.
    send_kinds: tuple[str, ...] = ()
    #: The send option that names one chat; empty when the channel has only one place to send to.
    target_keys: tuple[str, ...] = ()
    #: The rules (:data:`INBOUND_RULES`) that hold for what people write on this channel.
    inbound_rules: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.dialect not in DIALECTS:
            raise ValueError(f"unknown channel dialect: {self.dialect!r}")
        cap = self.max_message_length
        if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or cap < 16):
            raise ValueError("max_message_length must be an int of at least 16, or None")
        most = self.max_upload_bytes
        if most is not None and (type(most) is not int or most <= 0):
            raise ValueError("max_upload_bytes must be a positive int, or None")
        for field in ("recognises_media", "reads_media", "send_kinds", "target_keys", "inbound_rules"):
            kinds = getattr(self, field)
            if isinstance(kinds, (str, bytes)) or not isinstance(kinds, tuple):
                raise ValueError(f"{field} must be a tuple of names")
            if any(not isinstance(k, str) or not k for k in kinds):
                raise ValueError(f"{field} entries must be non-empty strings")
        foreign = set(self.send_kinds) - set(SEND_KINDS)
        if foreign:
            raise ValueError(f"unknown send kind: {sorted(foreign)}")
        if unruled := set(self.inbound_rules) - set(INBOUND_RULES):
            raise ValueError(f"unknown inbound rule: {sorted(unruled)}")
        # The honesty invariant, checked at construction so it cannot drift: an
        # adapter cannot declare it reads a kind it never recognised.
        unknown = set(self.reads_media) - set(self.recognises_media)
        if unknown:
            raise ValueError(
                f"reads_media not recognised by this channel: {sorted(unknown)}")


def presentation(descriptor: ChannelDescriptor) -> str:
    """How an answer for this channel is written, for the model, from what the channel can show."""
    if descriptor.speaks:
        return ("Your answer is heard, not read. Write what a person would say: short sentences, no Markdown, "
                "table, link or code.")
    shown = {DIALECT_PLAIN: "This channel shows plain text only: write no Markdown.",
             DIALECT_MARKDOWN: "Markdown is rendered here, tables and code blocks included.",
             DIALECT_TELEGRAM_HTML: "A part of Markdown is rendered here; avoid tables."}[descriptor.dialect]
    cap = descriptor.max_message_length
    return shown + (f" One message holds {cap:,} characters; a longer answer is sent in parts." if cap else "")


__all__ = [
    "DIALECTS", "DIALECT_MARKDOWN", "DIALECT_PLAIN",
    "DIALECT_TELEGRAM_HTML", "INBOUND_RULES", "REPLY_KIND", "SEND_KIND", "SEND_KINDS", "ChannelDescriptor",
    "presentation",
]
