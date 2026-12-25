"""Text that can be written down (H421). Standard library only.

JSON may name an emoji as two halves (surrogates), and a program or a model that sends its text in pieces may cut between
them. Python keeps such a half, but it has no UTF-8 form: SQLite, a file and a socket all refuse it.
"""
from __future__ import annotations


def whole_text(text: str) -> str:
    """*text* with the two halves of an emoji put together, and a half that stands alone as U+FFFD."""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


__all__ = ["whole_text"]
