"""
tokenizer.py — Token estimator for hybrid routing decisions.
Uses tiktoken cl100k_base when available, conservative Unicode fallback otherwise.
"""

from __future__ import annotations

import contextlib
import hashlib
import tempfile
from contextvars import ContextVar
from pathlib import Path

_UNREAD = object()
_ENCODING = _UNREAD
_OFFLINE_VOCABULARY: ContextVar[bool] = ContextVar("nerva_offline_vocabulary", default=False)


@contextlib.contextmanager
def offline_vocabulary():
    """Use cached vocabulary files if already on disk, never fetching over the network."""
    token = _OFFLINE_VOCABULARY.set(True)
    try:
        yield
    finally:
        _OFFLINE_VOCABULARY.reset(token)
#: The vocabulary in the data folder, and the digest the library itself holds it to.
VOCABULARY_FILE = "token_vocabulary.tiktoken"
VOCABULARY_SHA256 = "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7"
_MAX_BYTES = 8 * 1024 * 1024


def _vocabulary(address: str, _digest: str | None = None) -> bytes:
    """In the place of the library's own way, which asks the network by itself and keeps the answer in the temporary
    folder only, so that it asks again whenever the computer has started. The hub keeps a copy of its own, and fetches
    it once: the declared way out (H281), and not at all while everything has to stay local. Without it tokens are
    estimated."""
    from agents.core import outbound
    from agents.core.env_config import env_flag
    from agents.core.paths import data_path
    from agents.core.persistence.private_file import atomic_private_write

    kept = data_path(VOCABULARY_FILE)
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1 - the library names its copy so
    name = hashlib.sha1(address.encode(), usedforsecurity=False).hexdigest()
    of_the_library = Path(tempfile.gettempdir()) / "data-gym-cache" / name
    for copy in (kept, of_the_library):
        with contextlib.suppress(OSError):
            words = copy.read_bytes()
            if hashlib.sha256(words).hexdigest() == VOCABULARY_SHA256:
                return words
    if _OFFLINE_VOCABULARY.get() or env_flag("JARVIS_STRICT_LOCAL", False):
        raise OSError("not fetched: everything stays local")
    words = b""
    with outbound.download(address, "download:vocabulary", timeout=15.0) as body:
        for piece in body:
            words += piece
            if len(words) > _MAX_BYTES:
                raise OSError("this is not the vocabulary")
    if hashlib.sha256(words).hexdigest() == VOCABULARY_SHA256:
        with contextlib.suppress(OSError):
            kept.parent.mkdir(parents=True, exist_ok=True)
            atomic_private_write(kept, lambda stage: stage.write_bytes(words))
    return words


def load_encoding():
    """tiktoken's vocabulary, or None without it. Read once, when it is first wanted: it is fetched
    from the network when no copy is here, and a command that counts
    nothing (an offline import, a backup) must not connect anywhere. The hub reads it while it
    starts (``orchestrator``), so no turn waits for it."""
    global _ENCODING
    if _ENCODING is _UNREAD:
        try:
            import tiktoken
            import tiktoken.load

            tiktoken.load.read_file_cached = _vocabulary
            _ENCODING = tiktoken.get_encoding("cl100k_base")
        except Exception:
            if _OFFLINE_VOCABULARY.get():
                return None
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
