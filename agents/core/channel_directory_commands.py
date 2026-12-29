"""H062 — ``/sethome`` and ``/channels``: name a chat from inside it.

Both write ``channels.directory``, which decides where Nerva's own messages go from then on,
so the owner is checked again here as well as by the command tier, and the write is the
audited, administrator-pinnable settings write (``channels.directory.change``).
"""

from __future__ import annotations

import asyncio
from typing import Any

from .channels import directory

_USAGE = "Usage: /channels [list] | name <name> | forget <name>"
_OWNER_ONLY = "Only the owner can do that. Nothing changed."


def _here(principal: Any) -> directory.Destination | None:
    """The Telegram chat, and topic, this command was sent in."""
    if principal.channel != "telegram" or not principal.chat:
        return None
    topic = getattr(principal, "thread", None)
    try:
        kwargs = directory.parse_address(f"{principal.chat}:topic:{topic}" if topic else principal.chat)
    except ValueError:
        return None
    return directory.Destination("telegram", kwargs["chat_id"], kwargs.get("message_thread_id"))


async def _change(ctx: Any, name: str, destination: directory.Destination | None, *, replace: bool = False) -> str:
    """"" when saved, else the sentence that says why nothing changed."""
    try:
        await asyncio.to_thread(directory.change, ctx.orch, name, destination, replace=replace,
                                actor=ctx.principal.sender or "owner", surface=ctx.principal.channel)
    except directory.NotSaved as exc:
        return f"Nothing changed: {exc}."
    except Exception:  # noqa: BLE001 — a busy or unreadable store; the reply must not claim a change
        directory.logger.warning("channel directory: the change was not saved", exc_info=True)
        return "Nothing changed: the settings store is unavailable. Try again."
    return ""


def _seen_by(destination: directory.Destination) -> str:
    return " Everyone in this group will see them." if destination.chat_id < 0 else ""


async def sethome_command(ctx: Any) -> str:
    if not ctx.principal.admin:
        return _OWNER_ONLY
    wanted = (ctx.args or "").strip().lower()
    if wanted == "off":
        problem = await _change(ctx, directory.HOME, None)
        return problem or ("No home channel is set any more. Nerva's own messages to Telegram go to "
                           "the owner chat again. Save a reminder that sends files again to deliver it there.")
    if wanted:
        return "Usage: /sethome in the chat to use, or /sethome off. Nothing changed."
    here = _here(ctx.principal)
    if here is None:
        return "Send /sethome in the Telegram chat or topic Nerva should use as its home. Nothing changed."
    problem = await _change(ctx, directory.HOME, here, replace=True)
    return problem or ("This chat is now Nerva's home on Telegram: briefs, scheduled jobs and notices come "
                       f"here.{_seen_by(here)} Approvals still go to the owner chat. A reminder that sends files keeps "
                       "to the chat it was saved for and stops until you save it again. /sethome off undoes this.")


def _listing(ctx: Any) -> str:
    get_setting = ctx.orch.get_setting
    known = directory.names(get_setting)
    if not known:
        return f"No channel has a name yet. Send /channels name <name> in the chat it should mean. {_USAGE}"
    lines = ["Named channels:"]
    for name in known:
        try:
            place = directory.resolve(get_setting, name)
            where = f" — {place.channel} {place.address}" if ctx.principal.scope == "dm" else ""
        except directory.DirectoryError:
            where = " — not valid; declare it again"
        lines.append(f"#{name}{where}")
    return "\n".join([*lines, _USAGE])


async def channels_command(ctx: Any) -> str:
    if not ctx.principal.admin:
        return _OWNER_ONLY
    verb, _, rest = (ctx.args or "").strip().partition(" ")
    verb, rest = verb.lower(), rest.strip()
    if verb in {"", "list"}:
        return _listing(ctx)
    if verb not in {"name", "forget"} or not rest:
        return f"{_USAGE}. Nothing changed."
    name = directory.normalize_name(rest)
    if verb == "forget":
        problem = await _change(ctx, name or rest, None)
        return problem or f"#{name} is forgotten. A job that still delivers to it will fail and say so."
    if name is None or name == directory.HOME:
        return (f"{rest[:40]!r} cannot be used: {directory.NAME_RULE}; /sethome sets the home channel. "
                "Nothing changed.")
    here = _here(ctx.principal)
    if here is None:
        return "Send this in the Telegram chat or topic the name should mean. Nothing changed."
    problem = await _change(ctx, name, here)
    return problem or (f"This chat is now #{name}: a send or a scheduled job can deliver to it by that name."
                       f"{_seen_by(here)}")


__all__ = ["channels_command", "sethome_command"]
