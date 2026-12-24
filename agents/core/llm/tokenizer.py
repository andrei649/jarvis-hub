"""
tokenizer.py — Token estimator for hybrid routing decisions.
Uses tiktoken cl100k_base when available, conservative Unicode fallback otherwise.
"""

from __future__ import annotations

_UNREAD = object()
_ENCODING = _UNREAD


def load_encoding():
    """tiktoken's vocabulary, or None without it. Read once, when it is first wanted: the library
    fetches it from the network when its cache does not hold it, and a command that counts
    nothing (an offline import, a backup) must not connect anywhere. The hub reads it while it
    starts (``orchestrator``), so no turn waits for it."""
    global _ENCODING
    if _ENCODING is _UNREAD:
        try:
            import tiktoken
            _ENCODING = tiktoken.get_encoding("cl100k_base")
        except Exception:
            _ENCODING = None
    return _ENCODING


#: H297 — what one attached image costs the context window: about what a provider
#: charges for a 1,000 x 1,000-pixel image ((w*h)/750 tokens, rounded up). An image's
#: base64 bytes are not text the model reads, so no estimate counts them as tokens;
#: every accounting (the tool loop's compaction budget, a pinned job's window check)
#: charges this flat cost per image instead.
IMAGE_TOKEN_COST = 1_600


class MessageOfSize(str):
    """A stand-in for a message of *tokens* tokens, to ask the router where one would go
    (H208) without building half a megabyte of text. Its own text is empty."""

    tokens: int

    def __new__(cls, tokens: int) -> MessageOfSize:
        self = super().__new__(cls)
        self.tokens = tokens
        return self


def estimate_tokens(text: str) -> int:
    if isinstance(text, MessageOfSize):
        return text.tokens
    if encoding := load_encoding():
        return len(encoding.encode(text))
    # ASCII prose keeps the historical estimate. Without a tokenizer, count
    # each non-ASCII UTF-8 byte conservatively: rare Unicode can consume several
    # tokens per character and must not bypass a known context-window limit.
    ascii_chars = sum(char.isascii() for char in text)
    non_ascii_bytes = len(text.encode("utf-8", errors="replace")) - ascii_chars
    return ascii_chars // 4 + non_ascii_bytes + 1


def estimate_messages(messages: list[dict]) -> int:
    total = 0
    for msg in messages:
        total += estimate_tokens(msg.get("content", ""))
        total += estimate_tokens(msg.get("role", ""))
    return total
