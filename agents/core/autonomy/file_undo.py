"""What the owner can take back of one request to change a file.

The risk tier of such a request stays what it is: it decides who may approve it and where, and
nothing here changes that. A tier is no answer to "can I have my file back", though, and the file
tools do keep the file as it was, or refuse the change. So each place that shows the request says
this beside the tier, and names what a restore still needs on this hub.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

FILE_KINDS = ("toolrpc.file_write", "toolrpc.file_patch", "toolrpc.file_delete")
KERNEL_SWITCH, SIGNED_SWITCH = "NERVA_ACTION_KERNEL=1", "NERVA_TASK_MEDIATION=enforce"


def missing_switches(mode: str | None = None) -> list[str]:
    """The settings of the hub's environment that a checkpoint restore needs and does not have.
    *mode* is the running queue's, when there is one: it is what counts."""
    from ..kernel import kernel_enabled
    from .mediation_head_store import resolve_task_mediation_mode, task_mediation_mode_is_malformed

    if mode is None:
        mode = "off" if task_mediation_mode_is_malformed() else resolve_task_mediation_mode()
    return [name for name, on in ((KERNEL_SWITCH, kernel_enabled()), (SIGNED_SWITCH, mode == "enforce")) if not on]


def switches_sentence(missing: list[str]) -> str:
    return (f"To restore or clear a checkpoint, set {' and '.join(missing)} in the hub's .env and restart the hub"
            if missing else "")


def kept_copy(kind: Any, mode: str | None = None) -> dict | None:
    """``{"restorable", "label", "text"}`` for a request that keeps the file as it was, else None."""
    from ..owner_language import say

    if kind == "files.move":
        return {"restorable": True, "label": "restorable", "text": say(
            "Nothing is lost: it can be moved back, and a file that it replaces goes to the trash of the computer.",
            "Nu se pierde nimic: îl poți muta înapoi, iar fișierul pe care îl înlocuiește ajunge la coșul de gunoi "
            "al calculatorului.")}
    if kind == "files.trash":
        return {"restorable": True, "label": "restorable", "text": say(
            "It goes to the trash of the computer, and can be put back from there until the trash is emptied.",
            "Ajunge la coșul de gunoi al calculatorului, de unde îl poți pune înapoi până când coșul este golit.")}
    if str(kind or "") not in FILE_KINDS:
        return None
    missing = missing_switches(mode)
    text = say("The file as it is before this change is kept as a checkpoint, or the change is refused. ",
               "Fișierul de dinaintea modificării se păstrează ca punct de revenire, altfel modificarea este refuzată. ")
    text += (say(f"{switches_sentence(missing)}.",
                 f"Ca să readuci sau să ștergi un punct de revenire, pune {' și '.join(missing)} în .env-ul hub-ului "
                 "și repornește hub-ul.") if missing else
             say("Put it back with `nerva checkpoints restore`, until old checkpoints are cleared.",
                 "Îl readuci cu `nerva checkpoints restore`, până când punctele de revenire vechi sunt șterse."))
    return {"restorable": not missing, "label": "restorable" if not missing else "copy kept", "text": text}


def kept_line(card: Mapping[str, Any]) -> str:
    """The sentence of a card that carries one, or "" (an older hub's card carries none)."""
    kept = card.get("kept_copy")
    text = kept.get("text") if isinstance(kept, Mapping) else None
    return text if isinstance(text, str) else ""


def undo_label(card: Mapping[str, Any], reversible: str, irreversible: str) -> str:
    """How a list marks the card: the tier's word, or that the file as it was is kept."""
    if card.get("reversible") is True:
        return reversible
    kept = card.get("kept_copy")
    label = kept.get("label") if isinstance(kept, Mapping) else None
    return label if label in ("restorable", "copy kept") else irreversible
