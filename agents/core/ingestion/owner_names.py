"""owner_names.py — which senders of an imported chat export are the owner.

An export names a sender the way that service or that phone shows them, so the owner lists the
names it uses for them in the setting ``memory.export_owner_names`` (/admin). A sender is the
owner only when its whole name is one of those: a message of the owner's is not marked as
outside text, so a near match (a first name shared with a contact, the "~ Name" WhatsApp puts
before a name a stranger chose) stays someone else's.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable

SETTING = ("memory", "export_owner_names")

# Direction marks and a byte order mark: WhatsApp puts them around names and at line starts.
INVISIBLE = dict.fromkeys(map(ord, "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"))
# Two code points for one Romanian letter: exports hold either the comma or the old cedilla.
_CEDILLA = str.maketrans("şţ", "șț")


def name_key(name: str) -> str:
    """*name* as it is compared: no invisible marks, one space, one spelling, any case."""
    text = unicodedata.normalize("NFKC", str(name or "").translate(INVISIBLE)).casefold()
    return " ".join(text.translate(_CEDILLA).split())


def split_names(value: str | Iterable[str] | None) -> tuple[str, ...]:
    """The names in the setting: separated by commas, or by semicolons when one has a comma."""
    if isinstance(value, str):
        value = value.split(";" if ";" in value else ",")
    names = {name_key(name): " ".join(str(name).split()) for name in value or ()}
    names.pop("", None)
    return tuple(names.values())


def configured_names() -> tuple[str, ...]:
    """The names the owner set. Raises ``SettingsUnreadable`` when the store cannot be read:
    "no names" would turn every message of the owner's into someone else's."""
    from agents.core.settings_db import read_setting

    _found, value = read_setting(*SETTING)
    return split_names(value if isinstance(value, str) else "")
