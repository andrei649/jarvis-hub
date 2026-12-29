"""H080: the owner's ``command.before`` hooks, asked before a slash command runs.

Every place that runs a slash command asks here after its access gate: the registry, the owner's
fixed quick commands, the commands that change the conversation, and a skill or a bundle loaded by
its name. So a hook is never asked about a command its sender may not run, and nothing it answers
lets anybody run one.

A hook may stop a command or answer in its place. It may replace the words of a command only where
those words are text for a reader or a model (:attr:`agents.core.commands.SlashCommand.free_text`): in any
other command a word chooses what Nerva does (``/memory approve all``), and that choice is the owner's.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from .owner_language import say

logger = logging.getLogger("jarvis.command_hooks")

#: The words with which the owner stops Nerva, lets it go on, decides what waits, leaves plan mode
#: and finds out what he can do. They never wait for a hook: a hook that hangs, or that says no
#: to everything, must not stand between the owner and these.
NEVER_ASKED = frozenset({"pause", "stop", "resume", "restart", "cancel", "approve", "deny", "approvals", "plan",
                         "help", "whoami"})

#: The command that runs here was asked about already (its handler may come to another entrance).
_ASKED: ContextVar[str | None] = ContextVar("command_hooks_asked", default=None)


@dataclass(frozen=True)
class Asked:
    """What came of it: the *outcome* that ends the command, or the words it goes on with."""

    args: str
    outcome: Any = None
    changed_by: tuple[str, ...] = ()
    waited: bool = False


@contextmanager
def asked_about(name: str):
    token = _ASKED.set(name)
    try:
        yield
    finally:
        _ASKED.reset(token)


async def ask(name: str, args: str, *, orch: Any, principal: Any, may_rewrite: bool = False,
              session: str | None = None) -> Asked:
    """Ask the hooks about the command ``/name args``, which *principal* may run. *name* is the one it is
    registered under, however it was typed; *session* its conversation, when that is not the turn's."""
    if name in NEVER_ASKED:
        return Asked(args)
    return await _ask(name, args, orch=orch, principal=principal, may_rewrite=may_rewrite, session=session)


async def _ask(name: str, args: str, *, orch: Any, principal: Any, may_rewrite: bool = False,
               session: str | None = None) -> Asked:
    from .commands import CommandOutcome, CommandRegistry
    from .hooks import runner, store

    admin = getattr(principal, "admin", False) is True

    def accept(new: str) -> str | None:
        if not may_rewrite:
            return "not_for_this_command"
        parsed = CommandRegistry.parse(f"/{name} {new}")
        if parsed is None or parsed[0] != name or len(parsed[1]) < len(new.strip()):
            return "not_words_for_this_command"
        return None

    try:
        said = await runner.decide("command.before", {
            "command": name, "args": args, "channel": str(getattr(principal, "channel", "") or ""), "owner": admin,
            "session_id": str((getattr(orch, "session_id", "") if session is None else session) or "")}, accept=accept, orch=orch)
    except Exception:  # noqa: BLE001 — what could not be asked is not run
        logger.warning("the command.before hooks could not be asked", exc_info=True)
        said = {"verb": store.BLOCK, "failed": True, "name": "", "message": ""}
    if said["verb"] is None:
        changed = tuple(said["changed_by"])
        return Asked(CommandRegistry.parse(f"/{name} {said['text']}")[1] if changed else args, None, changed, said["asked"])
    if said["verb"] == store.HANDLED:
        text = said["message"] or say(f"Your hook “{said['name']}” took care of /{name}.",
                                      f"Hook-ul „{said['name']}” s-a ocupat de /{name}.")
        return Asked(args, CommandOutcome(name, "answered", text, quotes_a_program=True), (), True)
    if not said["failed"]:
        text = say(f"/{name} did not run. Your hook “{said['name']}” stopped it: {said['message']}",
                   f"/{name} nu a rulat. Hook-ul „{said['name']}” a oprit-o: {said['message']}")
    elif admin:
        text = say(f"/{name} did not run. {said['message']} You can switch the hook off on the Hooks page or with "
                   "`nerva hooks disable`; /stop, /pause and /approve never wait for a hook.",
                   f"/{name} nu a rulat. {said['message']} Poți opri hook-ul din pagina Hooks sau cu "
                   "`nerva hooks disable`; /stop, /pause și /approve nu așteaptă niciodată un hook.")
    else:
        text = say(f"/{name} cannot be run now.", f"/{name} nu poate fi rulată acum.")
    return Asked(args, CommandOutcome(name, "refused", text, quotes_a_program=True), (), True)


async def ask_about(text: str, *, orch: Any, principal: Any, session: str | None = None) -> Any:
    """The outcome that ends the command line *text* before it runs, or None. For a command that
    runs outside the registry; its words cannot be replaced."""
    from .commands import CommandRegistry

    parsed = CommandRegistry.parse(text)
    if parsed is None or _ASKED.get() == parsed[0]:
        return None
    return (await ask(*parsed, orch=orch, principal=principal, session=session)).outcome


async def ask_about_skills(names: Iterable[str], instruction: str, *, orch: Any, principal: Any) -> Any:
    """The same for skills, or a bundle of them, loaded by name: each is asked about under its own name
    (as ``/<name>`` is written, whatever was typed), with the whole instruction. One that has the name of
    a command in :data:`NEVER_ASKED` is a skill all the same."""
    from .skills.bundles import slugify

    for name in names:
        outcome = (await _ask(slugify(name), instruction, orch=orch, principal=principal)).outcome
        if outcome is not None:
            return outcome
    return None


__all__ = ["NEVER_ASKED", "Asked", "ask", "ask_about", "ask_about_skills", "asked_about"]
