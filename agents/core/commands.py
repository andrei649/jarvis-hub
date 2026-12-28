"""The chat slash-command plane (Hermes absorption, wave 1).

One registry serves every conversational surface — Telegram, the web chat, any channel
that reaches `Orchestrator.handle_input` — so `/status` means the same thing everywhere
and a command that stops the house is gated the same way everywhere. Before this, the
decision-inbox buttons worked on Telegram, but nothing let a person ask what was running,
stop it, or lift the emergency stop from the conversation they were already in.

Commands carry an access tier. `user` commands answer anyone the channel already admitted;
`admin` commands answer only a principal the turn established as the owner (the Telegram
owner allowlist / owner chat, or an admin token on the web endpoint). A non-owner asking
for an owner command is told so — never silently ignored, never quietly obeyed. Which
user-tier commands a non-owner may run in a DM or a group of each channel is the owner's
`commands.user_allowed_commands` (H058, `slash_access.py`), above a floor of `/help` and
`/whoami` that no setting removes.

Handlers here never perform a privileged effect themselves except through the same
module the HTTP routes call (the e-stop sentinel), and they never reach the model.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import re
import shlex
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from . import owner_language
from .owner_language import known, one_answer, say
from .principal import Principal

logger = logging.getLogger("jarvis.commands")

USER = "user"
ADMIN = "admin"

_COMMAND_RE = re.compile(r"^/([A-Za-z][A-Za-z0-9_-]*)(?:@\w+)?(?:\s+(.*))?$", re.DOTALL)
_MAX_ARGS = 2_000

#: H057 — built-in aliases, resolved to the canonical name at parse, before anything else
#: sees the command (the access gate, the handler, the audit), so an alias can never reach
#: what its canonical name may not. An alias never shadows a registered name (the registry
#: refuses to register one) and a session-changing command has no alias: the session
#: lifecycle recognises those by their own text. Kept short and unlikely as the name of an
#: owner's quick command or skill bundle (which an alias would now shadow: registry first).
ALIASES: dict[str, str] = {
    "h": "help",
    "me": "whoami",
    "estop": "pause",
    "unpause": "resume",
    "reminder": "remind",
    "ctx": "context",
}

#: H057 — iOS and macOS turn a typed ``--`` into an em dash (and some keyboards into an en
#: dash): an argument word that starts with one is read as the ``--flag`` it was typed as.
_SMART_FLAG = re.compile(r"(?:(?<=\s)|^)[\u2014\u2013](?=[A-Za-z])")

#: Telegram's command menu: a name of 1-32 lowercase letters, digits or ``_``, a
#: description of 1-256 characters, at most 100 commands per scope.
_TELEGRAM_NAME = re.compile(r"^[a-z0-9_]{1,32}$")
_TELEGRAM_USERNAME = re.compile(r"[A-Za-z0-9_]{5,32}\Z")
TELEGRAM_MENU_MAX = 100

_NERVA_SPECIAL = frozenset({"new", "reset", "undo", "btw", "steer", "redirect", "approve", "deny", "checkpoints", "rollback",
                            "bundle", "topic", "retry", "branch", "open", "compress"})


def telegram_menu(commands) -> list[dict]:
    """H057 — the ``setMyCommands`` projection of *commands* (``SlashCommand`` objects):
    names Telegram accepts, descriptions cut to its limit, at most
    :data:`TELEGRAM_MENU_MAX`, in name order. A name Telegram would refuse is left out
    rather than renamed (a menu entry must send exactly a command the registry knows)."""
    from .channels.native_metadata import name_allowed, safe_description

    menu: list[dict] = []
    for command in sorted(commands, key=lambda c: c.name):
        if command.requires_args is True:
            continue
        name = str(command.name)
        if _TELEGRAM_NAME.match(name) and name_allowed(name, name):
            menu.append({"command": name,
                         "description": safe_description(known(str(command.description or name)), 256)})
        if len(menu) >= TELEGRAM_MENU_MAX:
            break
    return menu


def normalise_args(args: str) -> str:
    """Arguments with a smart-dash flag (``\u2014global``) read as ``--global``."""
    return _SMART_FLAG.sub("--", args) if args else args


def _raw_command_name(text: str) -> str | None:
    if not isinstance(text, str):
        return None
    match = _COMMAND_RE.fullmatch(text.strip())
    return match.group(1).lower() if match else None


def command_text(text: str) -> bool:
    """Whether the owner typed a slash command. Nothing may be put in front of one: a note
    ahead of ``/undo`` would make it a message for the model."""
    return _raw_command_name(text) is not None


#: H065 — how the reply of the turn being answered has to be sent. The dict is shared with
#: every task the turn starts, so the command that answers marks the one its channel reads.
_REPLY_FORM: contextvars.ContextVar[dict | None] = contextvars.ContextVar("reply_form", default=None)


@contextmanager
def reply_form(*, buttons: bool = False):
    """Watch one inbound message's reply; ``["literal"]`` once a command that quotes a
    request or a held fact (``SlashCommand.literal``) answered it, under whatever name it
    was typed: a chat must show those words as they are, never render them as formatting.
    With *buttons* the channel can send a reply that carries some: ``["card"]`` is then what a
    command left with :func:`offer_card`, or None (H106)."""
    form = {"literal": False, "buttons": buttons, "card": None}
    token = _REPLY_FORM.set(form)
    try:
        yield form
    finally:
        _REPLY_FORM.reset(token)


def mark_reply_literal() -> None:
    """The answer being composed repeats words exactly: send this one as it stands too."""
    form = _REPLY_FORM.get()
    if form is not None:
        form["literal"] = True


def takes_buttons() -> bool:
    """Whether the answer being composed may carry buttons (:func:`reply_form`)."""
    return bool((_REPLY_FORM.get() or {}).get("buttons"))


def offer_card(card: Any) -> None:
    """Put *card*'s buttons under the answer being composed; its words are sent as they stand."""
    form = _REPLY_FORM.get()
    if form is not None and form["buttons"]:
        form.update(card=card, literal=True)


def reply_is_literal() -> bool:
    return bool((_REPLY_FORM.get() or {}).get("literal"))


#: H443: set by :func:`note_outside_words` while a command answers. A list, so a worker
#: thread's copy of the context marks the same one.
_OUTSIDE_WORDS: contextvars.ContextVar[list[bool] | None] = contextvars.ContextVar("outside_words", default=None)


def note_outside_words() -> None:
    """Say that the answer being composed quotes someone else: a held write, what a sub-agent
    or a program wrote, another person's title, a file. Called where that text is put in, so a
    command's fixed sentences and refusals are not counted. Outside a command: nothing."""
    seen = _OUTSIDE_WORDS.get()
    if seen is not None:
        seen.append(True)


def checkpoint_command_name(text: str) -> str | None:
    """Identify only raw checkpoint commands; recognition grants no authority."""
    name = _raw_command_name(text)
    return name if name in {"rollback", "checkpoints"} else None


#: H072: what ``/bg`` reads or stops, as opposed to an instruction it starts. A phone
#: keyboard capitalises the first letter, so case does not matter.
BACKGROUND_CONTROLS = frozenset({"", "status", "cancel", "stop"})

#: H072: when the message being answered arrived (``time.perf_counter``), before it waited for
#: its chat's lane or for a turn lease. ``/bg cancel`` answers beside the running turn, so it
#: can overtake a ``/bg`` instruction sent earlier; this tells the two apart.
MESSAGE_ARRIVED: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "nerva_message_arrived", default=None)


def side_question_command_name(text: str) -> str | None:
    """Identify a command answered beside a running turn: a raw ``/btw`` side question,
    ``/steer`` mid-turn guidance (H414/H395) or a ``/redirect`` (H236), a look at (or a stop of) background work (H072),
    which would otherwise wait for the very turn it asks about, the owner's ``/approve`` and
    ``/deny`` (H065), which the running turn may be waiting for, or (H060) a stop, its release and
    a look at what waits, which must not queue behind that turn; ``/cancel`` and ``/delete`` (H683) neither. Recognition
    grants no authority."""
    name = _raw_command_name(text)
    parsed = CommandRegistry.parse(text) if name is not None else None
    if parsed is not None and parsed[0] in BRAKES:
        return parsed[0]
    if parsed is not None and parsed[0] == "queue":
        from .held_input import queue_words

        return None if queue_words(text)[0] == "send" else "queue"     # sending one is a turn
    if name == "bg":
        words = (_COMMAND_RE.fullmatch(text.strip()).group(2) or "").strip().lower()
        return name if words in BACKGROUND_CONTROLS else None
    if name is None or name in {"btw", "steer", "redirect", "agents", "processes", "approve", "deny", "cancel", "delete"}:
        return name
    from .quick_commands import alias_target

    # The owner's own name for one of the two (commands.quick_commands) is the same command.
    target = alias_target(name)
    return target if target in {"approve", "deny"} else None


#: H060: the emergency stop, its release and ``/stop``'s own: also as ``/estop`` or ``/nerva stop``.
BRAKES = frozenset({"pause", "stop", "resume"})

#: H061: commands that only show or control what the hub does and make no model call. They
#: take none of the hub's turn places, so a full hub can still be inspected and stopped.
#: Leave a command out when its handler asks a model, builds something or changes sessions.
CONTROL_COMMANDS = frozenset({
    "help", "commands", "whoami", "status", "approvals", "sessions", "title", "recap", "steer", "redirect", "usage",
    "pause", "stop", "resume", "restart", "update", "jobs", "remind", "memory", "checkpoints", "rollback",
    "goal", "loop", "proactive", "heartbeat", "bg", "delegations", "context", "platform", "egress", "version",
    "agents", "processes", "approve", "deny", "queue", "cancel", "delete",
})


def control_command_name(text: str) -> str | None:
    """The :data:`CONTROL_COMMANDS` name *text* asks for, also under the owner's own name for
    ``/approve`` or ``/deny`` (a turn may be waiting for that answer); recognition grants no
    authority."""
    parsed = CommandRegistry.parse(text) if isinstance(text, str) else None
    if parsed is None:
        return None
    name = parsed[0] if parsed[0] in CONTROL_COMMANDS else side_question_command_name(text)
    if name == "queue" and side_question_command_name(text) is None:
        return None                        # ``/queue send N`` is that message's own turn
    return name if name in CONTROL_COMMANDS else None


def preappend_command_name(text: str) -> str | None:
    """A command the orchestrator answers *before* the turn is appended, so neither it
    nor its reply becomes a turn: the checkpoint operations and the ``/btw`` side
    question. Callers that prepare a message for the model (notes, ``@file`` refs)
    leave these alone."""
    return checkpoint_command_name(text) or side_question_command_name(text)


@dataclass
class CommandContext:
    orch: Any
    principal: Principal
    name: str
    args: str
    # Gateway-sealed original inbound provenance, present only for a matching
    # owner Telegram DM command after pairing and a confirmed inbox write.
    source: Any = None
    # Original command text, before argument normalization; /diff checks its
    # raw control characters before the shell-style path tokenizer runs.
    raw_text: str = ""
    # The agent this message is addressed to ("" when the hub chooses): /commands lists its skills.
    agent: str = ""


Handler = Callable[[CommandContext], "str | Awaitable[str]"]


@dataclass(frozen=True)
class SlashCommand:
    name: str
    description: str
    handler: Handler
    tier: str = USER
    usage: str = ""
    aliases: tuple[str, ...] = ()
    # Native pickers send a bare command. Metadata only; typed dispatch remains unchanged.
    requires_args: bool = False
    #: Its reply quotes what someone else worded and the owner decides by: a channel sends
    #: it whole and unformatted (:func:`reply_form`).
    literal: bool = False
    #: H243: the values of a ``<name>`` in ``usage``, by that name: a function of the running hub
    #: (``command_fills``). ``usage`` itself says the rest: a bare word is typed as it stands.
    fills: Mapping[str, Callable[[Any], Any]] = field(default_factory=dict, compare=False, repr=False)
    #: H080: its words are text for a reader or a model, and none of them chooses what Nerva does,
    #: approves or sends. Only then may the owner's ``command.before`` hook replace them.
    free_text: bool = False

    @property
    def summary(self) -> str:
        usage = f" {self.usage}" if self.usage else ""
        owner = say("  (owner)", "  (proprietar)") if self.tier == ADMIN else ""
        return f"/{self.name}{usage} — {known(self.description)}{owner}"


@dataclass(frozen=True)
class CommandOutcome:
    """What dispatch decided, so callers can log and record it honestly."""

    name: str
    status: str  # answered | queued | refused | unknown | failed | continue
    reply: str
    #: ``continue`` only (H668 ``/plan``): what the turn goes on to send the model as the
    #: user's message — a ``plan_commands.TurnRewrite``. Every other outcome ends the turn.
    continuation: Any = None
    #: H443: the reply is the hub's own words (:data:`OWN_WORDS`).
    own_words: bool = False
    #: H443: a hub command that is not on that list, and whose handler did not say it quotes
    #: anyone (:func:`note_outside_words`).
    unlisted: bool = False
    #: H080: the reply holds words that a hook of the owner's printed.
    quotes_a_program: bool = False

    @property
    def taint(self) -> str | None:
        """Why the stored reply takes the conversation off the clean list, or None when it does
        not. A refusal, an unknown command and a request put in a queue are fixed sentences."""
        from .learning.memory_proposals import COMMAND_REPLY, COMMAND_UNPROVEN

        if self.quotes_a_program:
            return COMMAND_REPLY
        if self.own_words or self.status in ("refused", "unknown", "queued"):
            return None
        return COMMAND_UNPROVEN if self.unlisted else COMMAND_REPLY


#: H443: the built-in commands whose reply never shows text from outside the conversation it
#: is given in (a held write, another conversation, a sub-agent, a program, a file, a
#: server): only what the hub says of itself, of its own commands and skills, or of this
#: conversation, and what the owner just typed. After any command not listed the conversation
#: is no longer known to be clean (``command_unproven``: what is saved from it waits); it is
#: known unclean (``command_reply``) only when the answer quotes someone.
OWN_WORDS = frozenset({
    "help", "commands", "whoami", "status", "approvals", "title", "new", "reset", "topic", "undo", "retry",
    "branch", "open", "save", "recap", "btw", "steer", "redirect", "usage", "pause", "stop", "resume", "restart", "remind",
    "voice", "personality", "model", "moa", "queue", "reasoning", "refine", "bundles", "bundle", "reload_skills", "debug",
    "version", "profile", "plan", "learn", "loop", "proactive", "sethome", "context", "compress", "skin",
    "verbose"})


class HubWords(str):
    """A reply of a command that can show outside text and, this time, shows none."""


def _oversized(name: str, text: str) -> CommandOutcome | None:
    """The refusal for a command whose text is longer than it may be, or None. Asked only
    once the access gate let the sender reach *name* (H058): input checks never answer
    in place of a denial."""
    if len(text.strip()) <= _MAX_ARGS:
        return None
    if name in {"rollback", "checkpoints"}:
        return CommandOutcome(name, "refused", say("Checkpoint command is too long; nothing changed.",
            "Comanda pentru puncte de revenire este prea lungă; nu s-a schimbat nimic."))
    if name == "kanban":
        return CommandOutcome(name, "refused", say("Kanban command is too long; nothing changed.",
            "Comanda Kanban este prea lungă; nu s-a schimbat nimic."))
    if name == "blueprint":
        # H458: the end of a cut line is the instruction the owner did not see dropped.
        return CommandOutcome(name, "refused", say(f"/{name} is longer than {_MAX_ARGS} characters; nothing was scheduled.",
            f"/{name} are mai mult de {_MAX_ARGS} de caractere; nu s-a programat nimic."))
    if name == "learn":
        return CommandOutcome(name, "refused", say(f"/{name} is longer than {_MAX_ARGS} characters; nothing was drafted.",
            f"/{name} are mai mult de {_MAX_ARGS} de caractere; nu s-a schițat nimic."))
    if name in {"steer", "redirect"}:       # H236: the end of a correction is as much of it as the beginning
        return CommandOutcome(name, "refused", say(f"/{name} is longer than {_MAX_ARGS} characters; the answer was not told.",
            f"/{name} are mai mult de {_MAX_ARGS} de caractere; nu s-a transmis nimic răspunsului."))
    if name in {"goal", "subgoal"}:
        # H462: a goal cut short is a different goal — a dropped "must not" line
        # would reach the approval card looking complete.
        return CommandOutcome(
            name, "refused", say(f"/{name} is longer than {_MAX_ARGS} characters; nothing was proposed or added.",
                f"/{name} are mai mult de {_MAX_ARGS} de caractere; nu s-a propus și nu s-a adăugat nimic."))
    return None


def nerva_refusal() -> str:
    """The answer to a ``/nerva`` line that names no command it can stand in for."""
    return say("Use /nerva <command> [arguments]; this command needs its direct slash form.",
               "Folosește /nerva <comandă> [argumente]; comanda aceasta are nevoie de forma ei directă.")


class CommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, SlashCommand] = {}
        self._aliases: dict[str, SlashCommand] = {}

    def register(self, command: SlashCommand) -> SlashCommand:
        """Add a command. A name already taken is refused, never overwritten.

        This used to be a plain dict assignment, which made the registry
        last-writer-wins. That was harmless while every caller was in-tree and
        registered once. It stops being harmless the moment an extension can
        declare a command: silently replacing ``/pause`` with third-party code is
        exactly the override Nerva does not offer, and no opt-in flag makes it
        safe. Refusing here is what lets the extension runtime hand a declared
        command straight to this registry without a second, weaker check.
        """
        if command.tier not in (USER, ADMIN):
            raise ValueError(f"unknown command tier {command.tier!r}")
        name = command.name.lower()
        if any(not isinstance(alias, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", alias)
               or alias == "nerva" for alias in command.aliases):
            raise ValueError("invalid command alias")
        names = (name, *command.aliases)
        if len(set(names)) != len(names):
            raise ValueError("duplicate command alias")
        for candidate in names:
            if self.get(candidate) is not None:
                raise ValueError(f"command already registered: {candidate}")
            if candidate in ALIASES:
                raise ValueError(f"command name is a built-in alias of /{ALIASES[candidate]}: {candidate}")
        self._commands[name] = command
        self._aliases.update((alias, command) for alias in command.aliases)
        return command

    def get(self, name: str) -> SlashCommand | None:
        return self._commands.get(name.lower()) or self._aliases.get(name.lower())

    def unregister(self, command: SlashCommand) -> bool:
        """Withdraw only the exact registration owned by the caller."""
        name = command.name.lower()
        if self._commands.get(name) is not command:
            return False
        del self._commands[name]
        for alias in command.aliases:
            if self._aliases.get(alias) is command:
                del self._aliases[alias]
        return True

    def commands(self) -> list[SlashCommand]:
        """Every registered command, by name — tier unfiltered (H058's policy reads it)."""
        return [command for _name, command in sorted(self._commands.items())]

    def visible(self, principal: Principal) -> list[SlashCommand]:
        """What *principal* may run here: every command for the owner; for anyone else
        the user-tier commands ``commands.user_allowed_commands`` allows in this channel
        and scope, and always ``/help`` and ``/whoami`` (H058)."""
        from .slash_access import allowed_names

        allowed = allowed_names(self, principal)
        return [
            command
            for _name, command in sorted(self._commands.items())
            if (command.tier == USER or principal.admin) and (allowed is None or command.name in allowed)
        ]

    def _suggest(self, name: str, principal: Principal, orch: Any = None, agent: str = "") -> str:
        """H231: the closest commands *principal* may run here, as " Did you mean /a (…) or
        /b (…)?" — or "". The names are :func:`command_resolution.suggestions`, which the quickbar
        asks too. Only what ``/commands`` lists for *principal* is named, so a guest never learns
        an owner command or a reset-trigger name the channel would refuse, and nothing is run: a
        guess is a suggestion, never a dispatch."""
        try:
            from .command_resolution import sentence, suggestions

            return sentence(suggestions(self, name, orch=orch, principal=principal, agent=agent))
        except Exception:      # a suggestion never breaks the unknown-command reply
            logger.debug("command suggestion failed", exc_info=True)
            return ""

    @staticmethod
    def parse(text: str) -> tuple[str, str] | None:
        match = _COMMAND_RE.match((text or "").strip())
        if not match:
            return None
        name = match.group(1).lower()
        args = normalise_args((match.group(2) or "").strip()[:_MAX_ARGS])
        if name == "nerva":
            # Parse the /nerva fallback into its canonical target before the busy-path
            # access probe, the cold-path gate and command.completed see it. Special
            # commands must keep their original preappend/session lifecycle route.
            if not args:
                return "help", ""
            sub = _COMMAND_RE.match("/" + args)
            canonical = ALIASES.get(sub.group(1).lower(), sub.group(1).lower()) if sub else None
            if canonical is None or canonical in _NERVA_SPECIAL | {"nerva"}:
                return "nerva", args
            name, args = sub.group(1).lower(), (sub.group(2) or "").strip()
        return ALIASES.get(name, name), args

    async def dispatch(self, text: str, *, orch: Any, principal: Principal, agent: str = "",
                       _quick_seen: frozenset[str] = frozenset()) -> CommandOutcome | None:
        """Answer a slash command, or return None when *text* is not one."""
        parsed = self.parse(text)
        if parsed is None:
            return None
        with one_answer():
            return await self._answer(*parsed, text=text, orch=orch, principal=principal, agent=agent,
                                      _quick_seen=_quick_seen)

    async def _answer(self, name: str, args: str, *, text: str, orch: Any, principal: Principal, agent: str,
                      _quick_seen: frozenset[str]) -> CommandOutcome:
        command = self.get(name)
        if name == "nerva":
            return self._observed(CommandOutcome("nerva", "refused", nerva_refusal()))
        if command is None:
            from .quick_commands import dispatch_quick

            # A quick command is judged by the access gate inside dispatch_quick, first.
            quick = await dispatch_quick(self, name, args, text=text, agent=agent,
                                         orch=orch, principal=principal, seen=_quick_seen)
            if quick is not None:
                return self._observed(quick)
            oversized = _oversized(name, text)
            if oversized is not None:
                return self._observed(oversized)        # a fixed name, not the sender's text
            # Deliberately NOT observed. `name` here is whatever the sender typed, so
            # emitting it would push arbitrary message text through a field that
            # promises to carry command names — a body leak wearing a safe label.
            close = await asyncio.to_thread(self._suggest, name, principal, orch, agent)    # reads skill folders
            return CommandOutcome(name, "unknown", say(f"Unknown command /{name}.{close} Try /help.",
                f"Comandă necunoscută: /{name}.{close} Încearcă /help."))
        from .slash_access import refusal

        # H058, the cold path: the access gate answers first — before any handler, and
        # before the input checks below, so a non-owner's oversized owner command gets the
        # audited denial, not a validation reply that skips the audit log. It stands in
        # front of the kernel kinds handlers cross, never for them.
        denied = await refusal(self, name, orch=orch, principal=principal)
        if denied is not None:
            # Observed: this name came from the registry, not from the sender.
            return self._observed(denied)
        if command.tier == ADMIN and not principal.admin:
            # The tier invariant stands even if the policy above ever misjudged.
            return self._observed(CommandOutcome(
                name,
                "refused",
                say(f"/{name} is an owner command — send it from the owner's channel or with an admin token.",
                    f"/{name} este o comandă a proprietarului — trimite-o de pe canalul proprietarului sau cu un "
                    "jeton de administrator."),
            ))
        oversized = _oversized(name, text)
        if oversized is not None:
            return self._observed(oversized)
        from . import command_hooks

        # H080: the owner's hooks, once the sender may run it and before anything of it runs.
        asked = await command_hooks.ask(command.name.lower(), args, orch=orch, principal=principal,
                                        may_rewrite=command.free_text)
        if asked.outcome is not None:
            return self._observed(asked.outcome)
        if asked.waited:
            # That took time: what allowed the sender may be gone.
            denied = await refusal(self, name, orch=orch, principal=principal)
            if denied is not None:
                return self._observed(denied)
        if asked.changed_by:
            args, text = asked.args, f"/{name} {asked.args}"
            if (oversized := _oversized(name, text)) is not None:
                return self._observed(oversized)
        if name == "resume" and args:
            return self._observed(CommandOutcome(
                name, "refused", say("/resume and /unpause take no arguments. To continue a chat, use /open <title or ID>. Emergency stop unchanged.",
                    "/resume și /unpause nu primesc argumente. Ca să continui o conversație, folosește /open <titlu "
                    "sau ID>. Oprirea de urgență a rămas cum era.")))
        from . import command_scope

        if command_scope.edits_a_setting(command.name, args):
            told = await asyncio.to_thread(command_scope.told_first, principal, getattr(orch, "session_id", None))
            if told is not None:
                return self._observed(CommandOutcome(name, "refused", told))
        try:
            from .command_source import source_for_dispatch

            source = source_for_dispatch(text=text, principal=principal, orch=orch)
            self._started(command.name)
            form = _REPLY_FORM.get()
            if command.literal and form is not None:
                form["literal"] = True
            quoted: list[bool] = []
            watch = _OUTSIDE_WORDS.set(quoted)
            try:
                with command_hooks.asked_about(command.name.lower()):
                    result = command.handler(CommandContext(orch=orch, principal=principal, name=name, args=args,
                                                            source=source, raw_text=text, agent=agent))
                    if inspect.isawaitable(result):
                        result = await result
            finally:
                _OUTSIDE_WORDS.reset(watch)
            from .plan_commands import TurnRewrite

            if isinstance(result, TurnRewrite):
                if not principal.admin:          # only an owner command may continue a turn
                    return self._observed(CommandOutcome(name, "refused", say("Nothing changed.",
                        "Nu s-a schimbat nimic.")))
                return self._observed(CommandOutcome(name, "continue", result.reply, continuation=result))
            if asked.changed_by:
                # The words the hook put there may be anybody's, and the owner is told of them.
                told = say(f"(Your hook “{asked.changed_by[-1]}” changed what this command read to: {args})",
                           f"(Hook-ul „{asked.changed_by[-1]}” a schimbat ce a citit comanda în: {args})")
                return self._observed(CommandOutcome(name, "answered", f"{result}\n\n{told}", quotes_a_program=True))
            own = not quoted and (command.name in OWN_WORDS or isinstance(result, HubWords))
            return self._observed(CommandOutcome(name, "answered", str(result), own_words=own,
                                                 unlisted=not own and not quoted))
        except Exception:
            logger.warning("slash command /%s failed", name, exc_info=True)
            return self._observed(CommandOutcome(name, "failed", say(f"/{name} failed — check the hub log.",
                f"/{name} a eșuat — vezi jurnalul hub-ului."),
                                                 own_words=True))

    @staticmethod
    def _started(canonical: str) -> None:
        """Observe entry into a registered handler, or into a fixed quick command of the owner's, by
        the name it is configured under, without granting an extension control."""
        if type(canonical) is not str or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", canonical):
            return
        canonical = canonical.lower()
        try:
            from .extensions.events import EXTENSION_EVENTS

            EXTENSION_EVENTS.emit("command.started", command=canonical)
        except Exception as exc:
            logger.warning("slash command start observer unavailable: %s", type(exc).__name__)

    @staticmethod
    def _observed(outcome: CommandOutcome) -> CommandOutcome:
        """Tell watching extensions a command finished, and hand back the same outcome.

        The name and the status go out; the command's *reply* never does. An
        extension learns that `/status` ran, not what the hub said back — the reply
        can contain anything the handler chose to say, and this surface promises it
        carries no message bodies.
        """
        from .extensions.events import EXTENSION_EVENTS

        EXTENSION_EVENTS.emit("command.completed", command=outcome.name, status=outcome.status)
        return outcome


# ── the built-in commands ────────────────────────────────────────────────────


def _telegram_help_suffix(ctx: CommandContext) -> str:
    """Address group help examples only to the live, verified Telegram bot."""
    if ctx.principal.channel != "telegram" or ctx.principal.scope != "group":
        return ""
    try:
        adapter = ctx.orch.channel_manager.channels.get("telegram")
        generation = adapter._owner_once_generation
        username = adapter._bot_username
        if (adapter._running is not True
                or type(adapter._bot_id) is not int or adapter._bot_id <= 0
                or type(generation) is not str or not generation
                or adapter._verified_bot_generation != generation
                or type(username) is not str or not _TELEGRAM_USERNAME.fullmatch(username)):
            return ""
        return f"@{username}"
    except (AttributeError, TypeError):
        return ""


def _help(ctx: CommandContext) -> str:
    from .quick_commands import help_lines
    from .slash_access import answers_the_room, listed_names

    registry = getattr(ctx.orch, "commands", None)
    commands = registry.visible(ctx.principal) if isinstance(registry, CommandRegistry) else []
    if ctx.principal.admin:
        commands = [command for command in commands if answers_the_room(ctx.principal, command.name)]    # H278
    if commands and not ctx.principal.admin:
        # H058: what this door will run — on a channel, not a command whose text is a reset trigger.
        listed = listed_names(registry, ctx.principal, orch=ctx.orch)
        commands = [command for command in commands if listed is None or command.name in listed]
    suffix = _telegram_help_suffix(ctx)
    lines = [command.summary.replace(f"/{command.name}", f"/{command.name}{suffix}", 1)
             for command in commands]
    if ctx.principal.admin and isinstance(registry, CommandRegistry):
        for line in help_lines(registry, ctx.principal):
            name, separator, rest = line.partition(" — quick ")
            lines.append(f"{name}{suffix}{separator}{rest}" if suffix and separator else line)
    if not ctx.principal.admin:
        lines.append(say("Owner commands (such as /pause, /resume, /stop, /remind and /refine) answer only "
                     "the owner's channel.",
            "Comenzile proprietarului (cum sunt /pause, /resume, /stop, /remind și /refine) răspund doar pe "
            "canalul proprietarului."))
    return "\n".join(lines) if lines else say("No commands are registered.",
        "Nu este înregistrată nicio comandă.")


def _commands(ctx: CommandContext) -> str:
    from .command_discovery import reply

    return reply(ctx)


def _whoami(ctx: CommandContext) -> str:
    """H058 — who this hub takes you for here, and the exact commands you can run."""
    from .slash_access import whoami

    registry = getattr(ctx.orch, "commands", None)
    if not isinstance(registry, CommandRegistry):
        registry = CommandRegistry()
    return whoami(registry, ctx.principal, orch=ctx.orch)


async def _with_state(ctx: CommandContext, reply: str) -> str:
    """H064: *reply*, then where this conversation stands. The owner's only: a title is the
    opening words of a conversation (H413)."""
    session = getattr(ctx.orch, "session_id", None)
    if not session or ctx.principal.admin is not True:
        return reply
    from .session_commands import state_line

    return f"{reply}\n{await state_line(ctx.orch, str(session))}"


async def _session_status(ctx: CommandContext) -> str:
    return await _with_state(ctx, _status(ctx))


def _status(ctx: CommandContext) -> str:
    from agents import __version__
    from agents.core import estop, two_stops

    orch = ctx.orch
    backend = getattr(getattr(orch, "llm_router", None), "name", None) or "none"
    agents = getattr(orch, "agents", None) or {}
    state = estop.get_state()
    from . import owner_clock
    from .autonomy.mode import global_mode

    mode = global_mode(orch)     # H484: what the policy runs, never the raw setting
    lines = [
        say(f"Nerva {__version__} — backend {backend}, {len(agents)} agents loaded",
            f"Nerva {__version__} — motor {backend}, {len(agents)} agenți încărcați"),
        say(f"autonomy mode: {mode}",
            f"mod de autonomie: {mode}"),
        (
            say(f"e-stop: ENGAGED since {owner_clock.stamp(state.get('engaged_at') or '?')} — {state.get('reason') or 'no reason given'}",
                f"oprirea de urgență: ACTIVATĂ din {owner_clock.stamp(state.get('engaged_at') or '?')} — "
                f"{state.get('reason') or 'fără motiv'}")
            if state is not None
            else say("e-stop: not engaged",
                "oprirea de urgență: neactivată")
        ),
        *([other] if (other := two_stops.agents_stopped(orch)) else []),
    ]
    if ctx.principal.admin is True:
        from .live_changes import status_lines

        lines += status_lines(orch)              # H672: what was changed and is not in use yet
    session = getattr(orch, "session_id", None)
    if session and ctx.principal.admin is not True:
        lines.append(f"session: {session}")      # the owner's reply ends with its state instead
    return "\n".join(lines)


async def _list_sessions(ctx: CommandContext) -> str:
    """``/sessions``, then where this chat is: its conversation may be older than the five.
    H438: with a verb, what ``session_verbs`` does with it, for the owner."""
    if ctx.args.strip():
        if ctx.principal.admin is not True:
            return say("Only the owner can manage conversations. /sessions alone lists the recent ones.",
                "Doar proprietarul poate administra conversațiile. /sessions singur le arată pe cele recente.")
        from . import session_verbs

        return await _with_state(ctx, await session_verbs.run(ctx.orch, ctx.args) or "")
    return await _with_state(ctx, _sessions(ctx))


def _sessions(ctx: CommandContext) -> str:
    checkpoints = getattr(ctx.orch, "checkpoints", None)
    # H440: the sessions nobody continued yet — the newest part of a continued chat, not
    # the parts before it — so every id printed is one to resume. Archived chats are not
    # in this list, as they are not in the HUD's.
    # Third review: as ``GET /sessions`` does, an imported or derived chat is the owner's
    # alone (left out before the limit), and a continued session that was used again is
    # listed — its later turns are in no continuation — and marked as an earlier part.
    # H435: a paired guest or a visitor is told of the conversation they are in, never of the
    # others; a guest at the HUD of the ones their list shows.
    owner = bool(ctx.principal.admin)
    from .session_access import guest_turn

    if not owner and ctx.principal.channel != "web":
        sid = getattr(ctx.orch, "session_id", None)
        shared = getattr(ctx.orch, "on_shared_session", None)
        return say(f"This conversation: {sid}",
            f"Conversația aceasta: {sid}") if sid and callable(shared) and not shared() else say("No sessions recorded.",
            "Nu este înregistrată nicio conversație.")
    apart = {"guest_only": True} if guest_turn() and not owner else {}
    rows = (checkpoints.get_sessions(limit=5, archived=False, native_only=not owner, hide_continuations=True, **apart)
            if checkpoints is not None else [])
    if not rows:
        return say("No sessions recorded.",
            "Nu este înregistrată nicio conversație.")
    from agents.core import own_messages
    from agents.core.session_commands import imported
    from agents.core.session_titles import title_fields

    continued = getattr(checkpoints, "continued_sessions", None)
    continued = continued([row.get("session_id") or row.get("id") for row in rows]) if callable(continued) else set()
    lines = []
    for row in rows:
        sid = row.get("session_id") or row.get("id") or "?"
        started = row.get("started_at") or ""
        # H413: a title is the opening words of the owner's conversation, so only the
        # owner sees it; a widget visitor or a paired guest gets the id and time.
        title = title_fields(row.get("metadata"))["title"] if owner else ""
        if title and (own_messages.others(checkpoints, sid) or imported(ctx.orch, sid)):
            note_outside_words()       # H443: someone else's opening words
        note = say("  (earlier part, still in use)",
            "  (o parte mai veche, încă folosită)") if sid in continued else ""
        here = say("  (this conversation)",
            "  (conversația aceasta)") if owner and sid == getattr(ctx.orch, "session_id", None) else ""
        lines.append(f"{sid}  {started}  {title}".rstrip() + note + here)
    how = say(" (/open <title or ID> switches to one)",
        " (/open <titlu sau ID> trece la una)") if owner else ""
    return say(f"Recent sessions{how}:\n",
        f"Conversații recente{how}:\n") + "\n".join(lines)


def _title(ctx: CommandContext) -> str:
    """Read or rename only the conversation bound to this turn."""
    from .session_titles import TitleRefused, human_title
    from .validation import is_valid_session_id

    session = getattr(ctx.orch, "session_id", None)
    store = getattr(ctx.orch, "checkpoints", None)
    if not session or not is_valid_session_id(session) or store is None:
        return say("There is no conversation here to title.",
            "Nu este aici nicio conversație căreia să-i dai un titlu.")
    if not ctx.args:
        current = store.session_title(session)["title"]
        return say(f"This conversation is titled {current}",
            f"Conversația aceasta se numește {current}") if current else say("This conversation has no title yet.",
            "Conversația aceasta nu are încă un titlu.")
    title = human_title(ctx.args)
    if not title:
        return say("A title must be one line of 1 to 100 characters. Nothing changed.",
            "Un titlu are un singur rând, cu 1 până la 100 de caractere. Nu s-a schimbat nimic.")
    try:
        done = store.rename_session(session, title)
    except TitleRefused as exc:
        if exc.reason == "title_taken":
            return say("Another conversation already goes by that name. Nothing changed.",
                "Altă conversație are deja numele acesta. Nu s-a schimbat nimic.")
        return say("That name is reserved for selecting a conversation. Nothing changed.",
            "Numele acesta este rezervat pentru alegerea unei conversații. Nu s-a schimbat nimic.")
    if done is None:
        return say("The session store is unavailable. Nothing changed.",
            "Conversațiile salvate nu sunt disponibile. Nu s-a schimbat nimic.")
    if not done:
        return say("This conversation was not found. Nothing changed.",
            "Conversația aceasta nu a fost găsită. Nu s-a schimbat nimic.")
    return say(f"This conversation is now titled {title}",
        f"Conversația aceasta se numește acum {title}")


async def _rename(ctx: CommandContext) -> str:
    """``/title``, then the conversation it read or named (H064)."""
    return await _with_state(ctx, _title(ctx))


async def _usage(ctx: CommandContext) -> str:
    """H373 — what each cloud provider says is left, and any shared 429 hold; H064 — what
    this conversation used, from the hub's own ledger."""
    from agents.core.llm import quota

    from .session_commands import session_usage_line

    session = getattr(ctx.orch, "session_id", None)
    return await _with_state(ctx, f"{quota.render(quota.usage())}\n{session_usage_line(session)}")


async def _resume_hub(ctx: CommandContext) -> str:
    session = str(getattr(ctx.orch, "session_id", None) or "")
    return await _with_state(ctx, _with_other_stop(ctx, _resume(ctx) + await _held_input_back(ctx, session)))


async def _pause(ctx: CommandContext) -> str:
    return _with_other_stop(ctx, await _pause_reply(ctx))


def _with_other_stop(ctx: CommandContext, reply: str) -> str:
    """*reply*, and that the app's own stop is on when it is: neither stop lifts the other."""
    from .two_stops import agents_stopped

    other = agents_stopped(ctx.orch)
    return f"{reply} {other}" if other else reply


async def _pause_reply(ctx: CommandContext) -> str:
    """``/pause`` is the emergency stop. ``/stop`` also ends the turn running in this
    conversation and holds what is written after it (H060)."""
    from agents.core import held_input

    session = str(getattr(ctx.orch, "session_id", None) or "")
    if ctx.name != "stop":
        reply = _engage(ctx)
        if not reply.startswith(("Emergency stop lifted", "Oprirea de urgență a fost ridicată")):
            return reply
        return reply + await _held_input_back(ctx, session)
    stopped, held = _stop_here(ctx, session)          # first: the brake must not wait for the sentinel
    reply = _engage(ctx)
    if stopped:
        await held_input.record(ctx.orch, "chat.stop", session=session, surface=ctx.principal.channel,
                                stopped=stopped, held=held)
        reply = (say("Emergency stop engaged: no new autonomous work starts, and work already in flight finishes; "
                 "/resume lifts it. The reply being written in this chat was stopped; a step it had already "
                 "started may still finish, so check what changed.",
            "Oprirea de urgență este activată: nu mai pornește nimic autonom, iar ce rulează deja se "
            "termină; /resume o ridică. Răspunsul care se scria aici a fost oprit; un pas pe care îl "
            "începuse se poate termina totuși, așa că verifică ce s-a schimbat."))
    if held:
        reply += say(" New messages here wait unsent until /resume, or /queue resume to lift only that. /queue lists them.",
            " Mesajele noi de aici așteaptă netrimise până la /resume sau până la /queue resume, care ridică "
            "doar asta. /queue le arată.")
    return reply


def _stop_here(ctx: CommandContext, session: str) -> tuple[int, bool]:
    """Stop every turn of this conversation, whoever started it: ``/stop`` is the owner's."""
    from . import code_interruptions, held_input, turn_interrupts

    if not session:
        return 0, False
    scope, surface = held_input.scope_for(ctx.principal), ctx.principal.channel
    _stop_reading(ctx, (getattr(ctx.orch, "channels", None) or {}).get(surface))
    held_input.stopped_now(session, MESSAGE_ARRIVED.get())
    out = turn_interrupts.stop_and_hold(
        turn_interrupts.in_conversations([session]),
        lambda sid: held_input.pause(ctx.orch, sid, scope, surface=surface), named=False)
    code_interruptions.interrupt(session)
    return out


NOTHING_TO_CANCEL = "Nothing is being answered in this chat right now."
#: H683: a message taken in a moment ago begins within this; a ``/cancel`` waits that long for it.
CANCEL_WAIT_S = 1.0


def _stop_reading(ctx: CommandContext, adapter: Any) -> bool:
    """H528 — end the voice note of this chat's last answer: the owner any, another person their own."""
    who = ctx.principal
    if adapter is None or not who.chat or (who.admin is not True and not who.sender):
        return False
    return adapter.stop_reading(who.chat, str(who.thread or ""), asker=None if who.admin is True else who.sender)


async def _cancel(ctx: CommandContext) -> str:
    """H683 — ``/cancel``: end the answer being written in this conversation. Unlike ``/stop`` it
    engages no emergency stop and pauses nothing, so the person who asked may use it on their own
    answer when the owner lets them; the owner may on any."""
    from . import code_interruptions, held_input, turn_interrupts

    session = str(getattr(ctx.orch, "session_id", None) or "")
    adapter = (getattr(ctx.orch, "channels", None) or {}).get(ctx.principal.channel)
    until = time.monotonic() + CANCEL_WAIT_S
    while not (found := turn_interrupts.answering(session) if session else []):
        if _stop_reading(ctx, adapter):
            await held_input.record(ctx.orch, "chat.cancel", session=session, surface=ctx.principal.channel, reading=True)
            return say("The voice note being made here was stopped. The whole answer is in the text.",
                       "Mesajul vocal care se pregătea aici a fost oprit. Răspunsul întreg este în text.")
        if adapter is None or adapter.message_on_its_way() is not True:
            return say(NOTHING_TO_CANCEL, "Nu se răspunde la nimic în conversația aceasta acum.")
        if time.monotonic() >= until:
            return say("No answer is being written here right now: the one to your last message has not begun yet, "
                       "or it is written and on its way. Nothing was stopped.",
                       "Acum nu se scrie niciun răspuns aici: cel la ultimul mesaj nu a început încă sau este deja "
                       "scris și pe drum. Nu s-a oprit nimic.")
        await asyncio.sleep(0.05)
    if ctx.principal.admin is not True:
        if not ctx.principal.sender:
            return say("Nerva cannot tell here whose answer this is. Use the Stop button of the page. Nothing was stopped.",
                       "Nerva nu poate ști aici al cui este răspunsul. Folosește butonul Stop din pagină. Nu s-a oprit "
                       "nimic.")
        found = [turn for turn in found if turn.asker == ctx.principal.sender]
        if not found:
            return say("The answer being written here is for somebody else. Only they or the owner can stop it.",
                       "Răspunsul care se scrie aici este pentru altcineva. Doar acea persoană sau proprietarul "
                       "îl poate opri.")
    stopped = turn_interrupts.stop(found)
    code_interruptions.interrupt(session)
    await held_input.record(ctx.orch, "chat.cancel", session=session, surface=ctx.principal.channel, stopped=stopped)
    return say("The answer being written here was stopped. A step it had already started may still finish. "
               "Nothing else was stopped, and what you write next is answered as usual.",
               "Răspunsul care se scria aici a fost oprit. Un pas pe care îl începuse se poate termina totuși. "
               "Nimic altceva nu a fost oprit, iar ce scrii mai departe primește răspuns ca de obicei.")


async def _delete(ctx: CommandContext) -> str:
    """H683 — ``/delete`` as a reply to one of Nerva's answers: every message of that answer goes
    from the chat. Whose it is, and that it is one, says the delivery ledger, not the message."""
    from . import held_input

    channel = ctx.principal.channel
    adapter = (getattr(ctx.orch, "channels", None) or {}).get(channel)
    if adapter is None or not adapter.descriptor.supports_delete:
        return say("Nerva can delete its answers only in Telegram: reply to one there with /delete. Nothing was deleted.",
                   "Nerva își poate șterge răspunsurile doar în Telegram: acolo trimite /delete ca răspuns la unul. "
                   "Nu s-a șters nimic.")
    target = adapter.answered_message()
    if target is None:
        return say("Send /delete as a reply to the answer of mine that should go. Nothing was deleted.",
                   "Trimite /delete ca răspuns la mesajul meu care să dispară. Nu s-a șters nimic.")
    how, gone, parts = await ctx.orch.channel_manager.delete_reply(
        channel, *target, asker=ctx.principal.sender, owner=ctx.principal.admin is True)
    if gone:
        await held_input.record(ctx.orch, "chat.reply.delete", session=getattr(ctx.orch, "session_id", None),
                                surface=channel, deleted=gone, parts=parts)
    if how == "deleted":
        return say("Deleted from this chat. The conversation saved in Nerva still has it.",
                   "Șters din conversația de aici. Conversația salvată în Nerva încă îl păstrează.")
    if how == "partly" and not gone:
        return say("Telegram refused to delete it: a bot may delete its own message for 48 hours only. Nothing was deleted.",
                   "Telegram a refuzat ștergerea: un bot își poate șterge un mesaj doar 48 de ore. Nu s-a șters nimic.")
    if how == "unconfirmed" and not gone:
        return say("Telegram did not confirm that it is deleted. If it is still here, reply to it with /delete once more.",
                   "Telegram nu a confirmat ștergerea. Dacă mesajul este încă aici, trimite din nou /delete ca răspuns "
                   "la el.")
    if how in ("partly", "unconfirmed"):
        said = say(f"{gone} of the {parts} messages of that answer were deleted.",
                   f"Din cele {parts} mesaje ale răspunsului au fost șterse {gone}.")
        return said + (say(" Telegram refused the rest: it lets a bot delete a message for 48 hours only.",
                           " Restul au fost refuzate de Telegram: un bot poate șterge un mesaj doar 48 de ore.")
                       if how == "partly" else
                       say(" Telegram did not confirm the rest: send /delete once more, as a reply to a part that is "
                           "still here.",
                           " Restul nu au fost confirmate de Telegram: trimite /delete încă o dată, ca răspuns la o "
                           "parte rămasă."))
    return {
        "being_written": say("That answer is still being written. /cancel stops it; then it can be deleted.",
                             "Răspunsul acela încă se scrie. /cancel îl oprește; apoi poate fi șters."),
        "not_yours": say("That answer is for somebody else. Only they or the owner can delete it. Nothing was deleted.",
                         "Răspunsul acela este pentru altcineva. Doar acea persoană sau proprietarul îl poate șterge. "
                         "Nu s-a șters nimic."),
        "refused": say("The rules for sending on this channel do not allow it now. Nothing was deleted.",
                       "Regulile de trimitere ale canalului nu permit acum. Nu s-a șters nimic."),
    }.get(how, say("That is no answer of mine from the last 48 hours. A card that asks for a decision stays, and so "
                   "does anything older. Nothing was deleted.",
                   "Acela nu este un răspuns al meu din ultimele 48 de ore. O cerere de decizie rămâne, la fel și "
                   "mesajele mai vechi. Nu s-a șters nimic."))


async def _held_input_back(ctx: CommandContext, session: str) -> str:
    """Lifting the stop also lets this conversation's new messages run again."""
    from . import held_input

    scope = held_input.scope_for(ctx.principal)
    lifted = held_input.resume(ctx.orch, session, scope)
    if lifted:
        await held_input.record(ctx.orch, "chat.resume", session=session, surface=ctx.principal.channel)
    waiting = len(held_input.listing(ctx.orch, session, scope)["items"])
    return ((say(" New messages in this chat run again.",
        " Mesajele noi din conversația aceasta se trimit din nou.") if lifted else "")
            + (say(f" {waiting} still {'waits' if waiting == 1 else 'wait'} unsent: /queue lists them.",
                f" {waiting} "
                f"{'mesaj așteaptă încă netrimis' if waiting == 1 else 'mesaje așteaptă încă netrimise'}: /queue "
                "le arată.") if waiting else ""))


def _engage(ctx: CommandContext) -> str:
    from agents.core import estop

    # H084: the donor's in-band recovery spelling is scoped to /pause itself.
    # /stop remains an engaging owner command, even with the text "off".
    if ctx.name == "pause":
        argument = ctx.args.strip()
        if argument.lower() in {"off", "resume", "stop", "disengage"}:
            return _resume(ctx)
        if not argument:
            try:
                already = estop.get_state() is not None
            except Exception:
                return say("Emergency stop state unavailable; nothing changed.",
                    "Starea opririi de urgență nu este disponibilă; nu s-a schimbat nimic.")
            if already:
                return say("Emergency stop is already engaged. Use /pause off to resume.",
                    "Oprirea de urgență este deja activată. Folosește /pause off ca să reiei.")
    who = f"{ctx.principal.channel}:{ctx.principal.sender or 'owner'}"
    reason = ctx.args or f"/{ctx.name} from {who}"
    estop.engage(reason)
    return (
        say("Emergency stop engaged: no new autonomous work starts; chat keeps working; "
        "work already in flight finishes — there is no kill for a running step yet. /resume lifts it.",
            "Oprirea de urgență este activată: nu mai pornește nimic autonom; conversația merge mai departe; "
            "ce rulează deja se termină — un pas în curs nu poate fi încă oprit. /resume o ridică.")
    )


def _resume(ctx: CommandContext) -> str:
    from agents.core import estop

    return say("Emergency stop lifted; autonomous work resumes on the next tick.",
        "Oprirea de urgență a fost ridicată; lucrul autonom se reia la următorul ciclu.") if estop.disengage() else say("The emergency stop was not engaged.",
        "Oprirea de urgență nu era activată.")


#: What still works while the hub drains for a restart: the emergency stop and its release.
#: The handlers as :func:`build_default_registry` registers them (``channel_handler`` compares
#: identity, so a command of the owner's that took one of these names gets no such lane).
RECOVERY_HANDLERS = (_pause, _resume_hub)


_QUEUE_USAGE = ("Use /queue to list what waits, /queue send N or /queue drop N for one message, /queue edit N <new words> "
                "to change it, /queue hold <message> to keep one unsent, and /queue resume to let new messages run again.")


async def _queue(ctx: CommandContext) -> str:
    """H060 — the messages that wait unsent in this conversation, and what to do with each.
    ``/queue send N`` runs as that message's own turn; it gets here only when it cannot."""
    from . import held_input

    session, scope = str(getattr(ctx.orch, "session_id", None) or ""), held_input.scope_for(ctx.principal)
    surface = ctx.principal.channel
    verb, rest = held_input.queue_words(f"/queue {ctx.args}")
    if verb == "resume":
        lifted = held_input.resume(ctx.orch, session, scope)
        if lifted:
            await held_input.record(ctx.orch, "chat.resume", session=session, surface=surface)
        waiting = len(held_input.listing(ctx.orch, session, scope)["items"])
        return (say("New messages in this chat run again.",
            "Mesajele noi din conversația aceasta se trimit din nou.") if lifted else say("This chat was not paused.",
            "Conversația aceasta nu era în pauză.")) + (
            say(f" {waiting} still {'waits' if waiting == 1 else 'wait'} unsent: /queue lists them.",
                f" {waiting} "
                f"{'mesaj așteaptă încă netrimis' if waiting == 1 else 'mesaje așteaptă încă netrimise'}: /queue "
                "le arată.") if waiting else "")
    if verb == "hold":
        # The whole message as typed: ``args`` is cut to a command's length.
        typed = re.fullmatch(r"/(?:nerva\s+)?\S+\s+hold\s+(.+)", ctx.raw_text.strip(), re.DOTALL | re.IGNORECASE)
        if typed is None:
            return known(_QUEUE_USAGE)
        if not held_input.waits(ctx.orch, typed.group(1)):
            return say("A command does not wait; send it on its own. Nothing was kept.",
                "O comandă nu așteaptă; trimite-o singură. Nu s-a păstrat nimic.")
        return held_input.hold(ctx.orch, session, scope, typed.group(1), agent=ctx.agent, surface=surface).text
    if verb == "edit":
        typed = re.fullmatch(r"/(?:nerva\s+)?\S+\s+edit\s+(#?\d+)\s+(.+)", ctx.raw_text.strip(), re.DOTALL | re.IGNORECASE)
        number = held_input.number_in(typed.group(1)) if typed else None
        if number is None:
            return known(_QUEUE_USAGE)
        found = held_input.find(ctx.orch, session, scope, number=number)
        if found is None:
            return say(f"No message #{number} waits in this chat. Nothing was changed. /queue lists them.",
                f"Niciun mesaj #{number} nu așteaptă în conversația aceasta. Nu s-a schimbat nimic. /queue le arată.")
        if held_input.private_to_hub(found["agent"], surface):
            return say(f"Message #{number} is for {found['agent']}: it is changed only in Nerva's own window or terminal. "
                "Nothing was changed.",
                f"Mesajul #{number} este pentru {found['agent']}: se schimbă doar în fereastra sau în terminalul Nervei. "
                "Nu s-a schimbat nimic.")
        receipt = held_input.edit(ctx.orch, session, scope, found["id"], typed.group(2), was=found["text"])
        if receipt.state == "edited":
            await held_input.record(ctx.orch, "chat.held.edit", session=session, surface=surface, number=number)
        return receipt.text
    if verb in {"send", "drop"}:
        number = held_input.number_in(rest)
        if number is None:
            return known(_QUEUE_USAGE)
        found = held_input.find(ctx.orch, session, scope, number=number)
        if found is None:
            return say(f"No message #{number} waits in this chat. Nothing was sent or dropped. /queue lists them.",
                f"Niciun mesaj #{number} nu așteaptă în conversația aceasta. Nu s-a trimis și nu s-a șters nimic. "
                "/queue le arată.")
        if verb == "send":
            return say(f"Message #{number} was not sent from here; it still waits. Send /queue send {number} on its own in the chat.",
                f"Mesajul #{number} nu a fost trimis de aici; încă așteaptă. Trimite /queue send {number} singur, "
                "în conversație.")
        receipt = held_input.drop(ctx.orch, session, scope, found["id"])
        if receipt.state == "dropped":
            await held_input.record(ctx.orch, "chat.held.drop", session=session, surface=surface, number=number)
        return receipt.text
    if verb:
        return known(_QUEUE_USAGE)
    shown = held_input.listing(ctx.orch, session, scope)
    head = (say("This chat is paused since you stopped a reply: new messages wait. /queue resume lets them run again.",
        "Conversația aceasta este în pauză de când ai oprit un răspuns: mesajele noi așteaptă. /queue "
        "resume le lasă să se trimită din nou.")
            if shown["paused"] else "")
    lines = [head] if head else []
    for item in shown["items"]:
        text = item["text"]
        if held_input.private_to_hub(item["agent"], surface):
            text = say(f"(for {item['agent']}; shown only in Nerva's own window or terminal)",
                f"(pentru {item['agent']}; se vede doar în fereastra sau în terminalul Nervei)")
        cut = " ".join(text.split())
        cut = cut if len(cut) <= 300 else cut[:300] + say("… (cut here; all of it is sent)",
            "… (tăiat aici; se trimite tot)")
        mark = "" if item["state"] == "held" else say(" (was sent, its reply was cut off: check what it did; it is not sent again)",
            " (a fost trimis, dar răspunsul s-a întrerupt: verifică ce a făcut; nu se mai trimite o dată)")
        lines.append(f"#{item['number']}{mark} {cut}")
    if not shown["items"]:
        lines.append(say("Nothing waits in this chat.",
            "Nimic nu așteaptă în conversația aceasta."))
    else:
        lines.append(say("/queue send N sends one, /queue edit N <new words> changes it, /queue drop N removes it.",
            "/queue send N trimite unul, /queue edit N <textul nou> îl schimbă, /queue drop N îl șterge."))
    for other, count in held_input.elsewhere(ctx.orch, session, scope):
        lines.append(say(f"{count} more in another conversation, {other}: open that one to send it.",
            f"încă {count} în altă conversație, {other}: deschide-o ca să le trimiți."))
    return "\n".join(lines)


#: The states /jobs writes, in Romanian; one that is not here is shown as it is.
_JOB_WORDS_RO = {"paused": "în pauză", "on": "activ", "off": "oprit", "ok": "reușită", "failed": "eșuată", "skipped": "omisă",
                 "unknown": "necunoscută", "pending": "în curs", "fresh": "merge", "waiting": "așteaptă primul apel",
                 "stale": "nu a mai dat semnal", "stopped": "oprit", "unavailable": "indisponibil"}


def _jobs(ctx: CommandContext) -> str:
    runner = getattr(ctx.orch, "jobs", None)
    if runner is None:
        return say("Scheduled jobs are not available on this hub.",
            "Sarcinile programate nu sunt disponibile pe acest hub.")
    from . import owner_clock, owner_language

    romanian = owner_language.of_the_pages() == owner_language.ROMANIAN

    def shown(stored: str) -> str:                      # stored in UTC; told on the owner's clock (H284)
        return owner_clock.stamp(stored, "%d.%m.%Y %H:%M" if romanian else "%Y-%m-%d %H:%M")

    jobs = runner.store.list()
    if not jobs and romanian:
        return ("Nicio sarcină programată. O pornești cu /remind <când> | <mesaj> "
                "sau alegi una gata făcută cu /suggestions ori /blueprint.")
    if not jobs:
        return ("No scheduled jobs. The owner can arm one with /remind <when> | <message>, "
                "or pick a ready-made one with /suggestions or /blueprint.")
    lines = []
    for job in jobs:
        state = "paused" if job.paused_reason else ("on" if job.enabled else "off")
        last = f"last {job.last_status} {shown(job.last_run_at)}" if job.last_status else "never ran"
        if romanian:
            state = _JOB_WORDS_RO.get(state, state)
            last = (f"ultima rulare: {_JOB_WORDS_RO.get(job.last_status, job.last_status)}, {shown(job.last_run_at)}"
                    if job.last_status else "nu a rulat încă")
        lines.append(f"{job.id} · {state} · {job.schedule_text} · {job.name} ({last})")
    if runner.scheduler_alive():
        from .scheduler_health import read_owner, read_pulse

        pulse = read_pulse(runner._scheduler())
        checked = shown(pulse["observed_at"])
        lines.append(f"planificator: {_JOB_WORDS_RO.get(pulse['state'], pulse['state'])} · verificat {checked}" if romanian
                     else f"scheduler: {pulse['state']} · checked {checked}")
        owner = read_owner(runner._scheduler(), runner.store)
        if owner["state"] == "other_process" and not owner["expected"]:
            lines.append("atenție: alt proces ține planificatorul acestui profil; vezi nerva jobs doctor" if romanian
                         else "warning: another process owns this profile's scheduler; see nerva jobs doctor")
    else:
        lines.append("planificator: NU RULEAZĂ — nimic nu va porni" if romanian
                     else "scheduler: NOT RUNNING — nothing will fire")
    return "\n".join(lines)


def _remind(ctx: CommandContext) -> str:
    runner = getattr(ctx.orch, "jobs", None)
    if runner is None:
        return say("Scheduled jobs are not available on this hub.",
            "Sarcinile programate nu sunt disponibile pe acest hub.")
    when, sep, message = ctx.args.partition("|")
    when, message = when.strip(), message.strip()
    from . import owner_language

    romanian = owner_language.of(when) == owner_language.ROMANIAN
    if (not sep or not when or not message) and romanian:
        return ("Folosire: /remind <când> | <mesaj>, de exemplu /remind în fiecare zi la 7 | ședința în 15 minute "
                "sau o singură dată: /remind peste 30 de minute | pauză, /remind mâine la 9 seara | sună la bancă")
    if not sep or not when or not message:
        return ("Usage: /remind <when> | <message> — e.g. /remind every weekday at 7 | stand-up in 15 minutes, "
                "or once: /remind in 30m | stretch, /remind tomorrow at 9 | call the bank")
    from .autonomy.jobs_routes import answer_here, answers_in

    try:
        job, _first_run, confirmation = runner.arm(
            name=message[:60],
            schedule_text=when,
            action={"type": "remind", "message": message},
            blueprint="reminder",
            **answer_here(ctx.principal, ctx.orch),
        )
    except ValueError as exc:
        return (f"Nu am programat nimic: {owner_language.reason(exc, when)}" if romanian
                else f"Could not arm that: {exc}")
    if romanian:
        return (f"Programat {job.id}: {confirmation} — {message}. {answers_in(runner, job, romanian=True)}"
                "/jobs le arată pe toate; din HUD sau cu `nerva jobs` o pui în pauză ori o ștergi.")
    return (f"Armed {job.id}: {confirmation} — {message}. {answers_in(runner, job)}"
            "/jobs lists it; the HUD or `nerva jobs` can pause or delete it.")


def _voice_not_used() -> str:
    """Why the voice in Settings is replaced by a stock one now, when it is (H525). Blocking."""
    from .voice import voice_consent

    _name, found, answer = voice_consent.configured()
    if answer.allowed:
        return ""
    # A named command that is gone is not replaced (H517): the reply stays text.
    gone = found.backend == "provider" and answer.reason == "unusable"
    return say(f" {'Nothing is spoken' if gone else 'A stock voice speaks'} for now: {answer.message}",
               f" {'Nu se rostește nimic' if gone else 'Vorbește o voce standard'} deocamdată: {answer.message}")


async def _voice(ctx: CommandContext) -> str:
    """Per-chat voice mode (Hermes ``/voice``): off, voice-for-voice, or always.

    Set by the chat, for the chat, off by default — speaking a reply hands its
    text to the host's text-to-speech backend, which may be a cloud service, so
    the answer names the backend that would do the speaking.
    """
    from .channels import voice_mode
    from .channels.spoken_reply import SpokenReply

    chat = ctx.principal.chat
    if not chat:
        return (
            say("Voice mode is set per chat on a chat channel such as Telegram; "
            "there is no chat here to set it for.",
                "Modul de voce se alege pentru fiecare conversație de pe un canal, de exemplu Telegram; aici nu "
                "este o astfel de conversație.")
        )
    speaker = SpokenReply()
    engine = (
        say(f"Replies would be spoken by {speaker.backend_label()}.",
            f"Răspunsurile ar fi rostite cu {speaker.backend_label()}.")
        if speaker.is_available
        else say("No text-to-speech engine is installed on this host yet, so replies stay text "
        "until one is (pip install edge-tts, or pip install piper-tts for a fully local voice "
        "with its .onnx models in <data>/voice/piper, or pip install kokoro-onnx for English; docs/VOICE.md).",
            "Pe acest calculator nu este instalat încă niciun motor de voce, așa că răspunsurile rămân text "
            "(pip install edge-tts, sau pip install piper-tts pentru o voce complet locală, cu modelele "
            ".onnx în <data>/voice/piper, sau pip install kokoro-onnx pentru engleză; docs/VOICE.md).")
    ) + await asyncio.to_thread(_voice_not_used)
    usage = say("Usage: /voice off | voice | always.",
        "Folosire: /voice off | voice | always.")
    store = voice_mode.default_store()
    wanted = (ctx.args or "").strip().lower()
    if not wanted:
        mode = store.get(ctx.principal.channel, chat)
        return (
            say("Voice mode here: ", "Vocea aici: ") + f"{mode} — {known(voice_mode.DESCRIPTIONS[mode])}. {usage} {engine}"
        )
    if wanted not in voice_mode.MODES:
        return say(f"Unknown voice mode {wanted[:24]!r}. {usage}",
            f"Mod de voce necunoscut: {wanted[:24]!r}. {usage}")
    store.set(ctx.principal.channel, chat, wanted)
    if wanted == voice_mode.OFF:
        return say("Voice mode here is now off — text only.",
            "Vocea este acum oprită aici — doar text.")
    return say("Voice mode here is now ", "Vocea aici este acum: ") + f"{wanted} — {known(voice_mode.DESCRIPTIONS[wanted])}. {engine}"


def _verbose(ctx: CommandContext) -> str:
    """Hermes ``/verbose``: what this chat is shown while a long turn runs (H068)."""
    from .channels import profile, reply_stream, turn_progress

    who = ctx.principal
    adapter = (getattr(ctx.orch, "channels", None) or {}).get(who.channel)
    if not who.chat or not reply_stream.can_edit(adapter):
        return (say("What a long turn shows is set per chat, on a channel where a message can be edited, such as "
                "Telegram. There is no such chat here; nothing changed.",
            "Ce arată un mesaj lung se alege pentru fiecare conversație de pe un canal unde mesajele se pot "
            "modifica, de exemplu Telegram. Aici nu este o astfel de conversație; nu s-a schimbat nimic."))
    usage = say("Usage: /verbose quiet | tools | log | default.",
        "Folosire: /verbose quiet | tools | log | default.")
    wanted = (ctx.args or "").strip().lower()
    if wanted and wanted not in (*turn_progress.LEVELS, "default"):
        return say(f"Unknown level {wanted[:24]!r}; nothing changed. {usage}",
            f"Nivel necunoscut: {wanted[:24]!r}; nu s-a schimbat nimic. {usage}")
    store = turn_progress.levels()
    if wanted:
        store.set(who.channel, who.chat, None if wanted == "default" else wanted)
    level, source = turn_progress.level_and_source(
        ctx.orch.get_setting, who.channel, who.chat, owner=True, group=who.scope != "dm",
        said=profile.set_level(ctx.orch, who.channel, who.chat, who.thread))
    whose = {"verbose": say("set for this chat", "ales pentru conversația aceasta"),
             "global": say(f"from {turn_progress.SETTING}", f"din {turn_progress.SETTING}"),
             "topic": say("from the verbosity you gave this topic", "din nivelul de detaliu dat acestui subiect"),
             "chat": say("from the verbosity you gave this chat", "din nivelul de detaliu dat acestei conversații"),
             "channel": say("from the verbosity you gave this channel", "din nivelul de detaliu dat acestui canal"),
             }[source]
    where = (say(" Everyone in this group reads the names.",
        " Toți cei din grup citesc numele.") if level == turn_progress.TOOLS and who.scope != "dm" else
             say(f" The file is {turn_progress.TOOL_LOG.path().name} in the hub's data folder.",
                 f" Fișierul este {turn_progress.TOOL_LOG.path().name}, în dosarul de date al hub-ului.") if level == turn_progress.LOG
             else "")
    return (say("Progress here: ", "Ce se arată aici: ")
            + f"{level} ({whose}): {known(turn_progress.DESCRIPTIONS[level])}.{where} {usage}")


_REFINE_REFUSALS = {
    "turn_in_flight": "A turn is still running in this conversation; try /refine again when it has answered.",
    "busy": "A review is already running; try again in a moment.",
    "daily_budget": "Today's review budget (learning.review_daily_budget) is spent; try again tomorrow.",
    "reviews_off": "Reviews are switched off: learning.review_daily_budget is 0.",
    "daily_budget_cut_off": ("At least half of today's review budget went to reviews the local model cut off or "
                             "left malformed; if they were cut off, raise learning.review_max_tokens "
                             "rather than the budget, or try again tomorrow."),
    "llm_error": ("The review could not run: it needs a local model, and none answered "
                  "(reviews never leave this machine)."),
    "llm_timeout": ("The local model did not finish the review in time; nothing was kept. "
                    "Try again, or with a narrower focus."),
    "review_cut_off": ("The local model spent its whole answer on thinking and wrote no review; nothing was "
                       "kept. Raise learning.review_max_tokens, or try a narrower focus."),
    "review_unparsed": ("The local model's review was cut off or malformed, so nothing was kept. Raise "
                        "learning.review_max_tokens, or try a narrower focus."),
    "empty_conversation": "There is no conversation here to review yet.",
    "not_owner": "Only the owner's own turns are reviewed; nothing was read or kept.",
    "no_tools": ("The review may use no tool, so it did not run: learning.review_tools names none. "
                 "Put memory or skill_propose in it (Console → Admin → Settings) to use /refine."),
    "no_scope": "The review could not place this turn, so it did not run; nothing was kept.",
    "foreign_history_not_promotable": ("This conversation was imported from another assistant; it is never "
                                       "reviewed into memory or skills."),
    "image_history_not_promotable": ("This conversation holds an image reading; it is never reviewed into "
                                     "memory or skills."),
    "unavailable": "The learning reviewer is not available on this hub.",
}


async def _refine(ctx: CommandContext) -> str:
    """H465 — Hermes' ``/refine [focus]``: review this conversation for durable memories
    and skill changes now, and say what was kept. A changed skill is a proposal that waits
    in the Decision Inbox, a new one waits in the pending skills list; facts land in the
    living memory (the reply says so when it is off). It runs whether or not the per-turn
    learning loop is on."""
    refine = getattr(ctx.orch, "refine", None)
    if refine is None:
        return known(_REFINE_REFUSALS["unavailable"])
    focus = " ".join((ctx.args or "").split())[:200]
    result = await refine(focus=focus)
    if not result.get("ran"):
        return known(_REFINE_REFUSALS.get(str(result.get("reason")), "The review did not run."))
    actions = [str(a) for a in result.get("actions") or []]
    if not actions:
        return say("Reviewed this conversation: nothing worth keeping.",
            "Am revizuit conversația: nimic de păstrat.")
    head = say(f"Reviewed this conversation (focus: {focus}):",
        f"Am revizuit conversația (subiect: {focus}):") if focus else say("Reviewed this conversation:",
        "Am revizuit conversația:")
    lines = [head, *[f"- {a}" for a in actions]]
    if any("patch proposed" in a for a in actions):
        lines.append(say("A skill change waits for your approval in the Decision Inbox.",
            "O schimbare de abilitate așteaptă aprobarea ta la Cereri de decizie."))
    if any("memory write" in a and "proposed" in a for a in actions):
        lines.append(say("Nothing was written to memory yet: read the held writes in Long-Term Memory "
                     "(GET /api/memory/proposals) and approve or reject them there or in the Decision Inbox.",
            "Nu s-a scris încă nimic în memorie: citește scrierile reținute la Memorie de lungă durată (GET "
            "/api/memory/proposals) și aprobă-le sau respinge-le acolo ori la Cereri de decizie."))
    if any("quarantined" in a for a in actions):
        lines.append(say("A new skill waits in the pending skills list (SELF-IMPROVEMENT) until you approve it.",
            "O abilitate nouă așteaptă în lista abilităților în așteptare până o aprobi."))
    return "\n".join(lines)


_BTW_SYSTEM = (
    "You answer a side question about a conversation you are shown. Answer from the "
    "conversation only, briefly and plainly; if it does not say, say so. Do not continue "
    "the conversation and do not address its participants."
)
_BTW_NO_MODEL = ("The side question could not be answered: it needs a local model, and none "
                 "answered (side questions never leave this machine).")


async def _btw(ctx: CommandContext) -> str:
    """H414/H669 — Hermes' ``/btw <question>``: a side question ABOUT this conversation,
    answered beside it by a **fork** that reads the whole conversation.

    Asked as the continuation of the conversation's last request where that is possible
    (``side_fork``: the same model reads what it read already and only the rest is new); as a
    transcript otherwise. ``/context`` says which it was and how much the two had in common.

    The transcript replays every turn of the session (oldest first, each turn whole — no
    per-turn cut), as much as the local model's window holds (``btw_fork_budget_chars``),
    redacted turn by turn first (secrets and personal data scrubbed, as before), with
    commands and their replies left out. It answers once through ``run_side_fork`` on the
    strict-local auxiliary rail, which offers the model no tools, so the fork cannot act.
    Its provider-certified usage is charged to the parent session in the cost ledger under
    the purpose ``btw`` (``session_usage`` shows it beside the turns). The orchestrator
    dispatches ``/btw`` before the turn is appended, so neither the question nor the
    answer becomes a turn."""
    from agents.core.llm.auxiliary_text import (
        BTW_MAX_TOKENS,
        BTW_QUESTION_CHARS,
        resolve_btw_fork_budget,
        run_side_fork,
        side_transcript,
    )

    question = " ".join((ctx.args or "").split())[:BTW_QUESTION_CHARS]
    if not question:
        return (say("Usage: /btw <question> — ask a side question about this conversation "
                "(e.g. /btw what did I ask first?); nothing is added to it.",
            "Folosire: /btw <întrebare> — pune o întrebare alăturată despre conversația aceasta (de ex. /btw "
            "ce am întrebat prima dată?); nu i se adaugă nimic."))
    orch = ctx.orch
    # As /recap: a turn with no session of its own runs on the owner's shared one, and
    # only the owner may ask about it. No probe counts as shared (fail closed).
    probe = getattr(orch, "on_shared_session", None)
    shared = bool(probe()) if callable(probe) else True
    if shared and not ctx.principal.admin:
        return say("This conversation is the owner's: /btw answers about it only for the owner.",
            "Conversația aceasta este a proprietarului: /btw răspunde despre ea doar proprietarului.")
    memory = getattr(orch, "memory", None)
    session = getattr(orch, "session_id", None)
    if memory is None or not session:
        return say("There is no conversation here to ask about yet.",
            "Nu este încă aici nicio conversație despre care să întrebi.")
    router = getattr(orch, "llm_router", None)
    if router is None:
        return known(_BTW_NO_MODEL)
    from agents.core.day_report import default_redactor
    from agents.core.learning.background_review import conversation_snapshot
    from agents.core.llm.data_handling import DataHandlingRefused
    from agents.core.llm.job_selection import SelectionError

    budget = await resolve_btw_fork_budget(router)
    turns = await memory.get_history(session)
    # Redact each turn's WHOLE content before anything is bounded: cutting first can split
    # a key so that no pattern matches and its prefix survives (the Redactor's own rule).
    # Only the newest window that can fill the budget is redacted (a long history is not
    # scanned whole on the event loop); the redactor also folds whitespace, so a turn
    # cannot forge a role line.
    redact = default_redactor()

    def transcript_of(rows) -> str:
        window, used = [], 0
        for turn in reversed(list(rows or [])):
            if not isinstance(turn, dict) or turn.get("content") is None or not str(turn["content"]).strip():
                continue
            content = str(turn["content"])
            if turn.get("agent_id") == "commands" or (
                    turn.get("role") == "user" and CommandRegistry.parse(content.strip()) is not None):
                continue
            clean = redact(content, limit=max(1, len(content)))
            window.append(dict(turn, content=clean))
            used += len(clean) + 16
            if used > budget:
                break
        return conversation_snapshot(window[::-1], limit=budget, per_turn=budget)

    transcript = transcript_of(turns)
    if not transcript:
        return say("There is no conversation here to ask about yet.",
            "Nu este încă aici nicio conversație despre care să întrebi.")
    from agents.core import side_fork
    from agents.core.turn_usage import detached_turn_usage, turn_usage_scope

    backend, model = _btw_route(router)
    core = getattr(orch, "_living_core_memory_block", None)
    core_memory = await asyncio.to_thread(core, freeze=False) if callable(core) else ""
    fork, why = await asyncio.to_thread(        # it scans the whole request for credentials
        side_fork.continued, str(session), list(turns or []), owner=ctx.principal.admin is True,
        channel=ctx.principal.channel, backend=backend, model=model, question=question, core_memory=core_memory,
        budget=budget, redact=redact, transcript=transcript_of)
    asked = [_BTW_SYSTEM, side_transcript(transcript, question)] if fork is None else [fork.system, fork.prompt]
    used_model = []
    started = time.time()
    try:
        # The fork's own collector, detached from any turn receipt: its usage is the
        # parent session's, charged below under ``btw``.
        with detached_turn_usage(), turn_usage_scope() as collector:
            try:
                answer = await run_side_fork(router, transcript, question, system=asked[0],
                                             max_tokens=BTW_MAX_TOKENS, temperature=0.2,
                                             continued=fork.prompt if fork is not None else None,
                                             on_model=used_model.append)
            finally:
                _charge_btw(str(session), collector.snapshot())
        side_fork.note(str(session), "transcript" if fork is None else "continued", why,
                       model=used_model[0] if used_model else model, system=asked[0], prompt=asked[1],
                       transcript_system=_BTW_SYSTEM, transcript_prompt=side_transcript(transcript, question),
                       usage=collector.snapshot())
    except SelectionError:
        return say("A job model pin is in force for this turn, and side questions do not run under one.",
            "Pentru mesajul acesta este fixat un model al sarcinii, iar întrebările alăturate nu rulează cu "
            "unul.")
    except DataHandlingRefused as exc:
        return say(f"The side question could not be answered: {exc}",
            f"Nu s-a putut răspunde la întrebarea alăturată: {exc}")
    except Exception:
        logger.warning("/btw: the local model did not answer", exc_info=True)
        return known(_BTW_NO_MODEL) + _btw_asked(ctx.principal, started)
    from agents.core.security.rag_guard import strip_egress_memory_fences

    answer = strip_egress_memory_fences(str(answer or "")).strip()
    return answer or say("The local model gave no answer to that.",
        "Modelul local nu a dat niciun răspuns.")


def _btw_route(router) -> tuple[object, str]:
    """The connection and the model a side question would use now, or ``(None, "")``."""
    from agents.core.llm.auxiliary_text import resolve_auxiliary_model, task_backend

    try:
        return task_backend(router, "oneshot"), resolve_auxiliary_model("oneshot", getattr(router, "active_model", None))
    except Exception:  # noqa: BLE001 — the question itself says why it has no model
        return None, ""


def _btw_asked(principal: Principal, since: float) -> str:
    """H261: for the owner, which server was asked after *since* and what happened."""
    from agents.core.llm.auxiliary_routes import last_failures

    failed = last_failures("oneshot") if principal.admin is True else []
    if not failed or failed[0]["at"] < since:
        return ""
    row = failed[0]
    where = f" at {row['place']}" if row["place"] else ""
    return f" Asked: {row['provider'] or 'local'}/{row['model']}{where} ({row['reason']})."


def _charge_btw(session_id: str, usage: dict) -> None:
    """H669 — the fork's usage goes to the parent session under the ``btw`` purpose.
    Counts the provider did not certify are recorded as unmeasured calls, never guessed."""
    calls = usage.get("api_calls") if isinstance(usage, dict) else None
    if type(calls) is not int or calls < 1:
        return
    try:
        from agents.core import cost_tracker

        inputs, outputs = usage.get("input_tokens"), usage.get("output_tokens")
        if inputs is None or outputs is None:
            cost_tracker.record_unmeasured("btw", session_id=session_id, purpose="btw", calls=calls)
            return
        cost_tracker.record("btw", int(inputs), int(outputs),
                            model=usage.get("model") or cost_tracker.UNPRICED_MODEL,
                            route="local", session_id=session_id, purpose="btw")
    except Exception:  # noqa: BLE001 — accounting never fails the answer
        logger.debug("/btw usage not recorded", exc_info=True)


def _steer(ctx: CommandContext) -> str:
    """H395 — deliver mid-turn course-correction to the owner's active turn in this session.

    Runs on the pre-append side-command lane so sending ``/steer`` while a turn holds the
    session lease neither blocks behind it nor interrupts running work. Never grants an
    ``ActionKernel`` approval.
    """
    from .turn_steer import MAX_STEER_CHARS, steer_owner_session

    if not ctx.principal.admin:
        return say("/steer is an owner command — send it from the owner's channel or with an admin token.",
            "/steer este o comandă a proprietarului — trimite-o de pe canalul proprietarului sau cu un jeton "
            "de administrator.")
    instruction = " ".join((ctx.args or "").split())[:MAX_STEER_CHARS]
    if not instruction:
        return (say("Usage: /steer <instruction> — guide a running turn in this conversation "
                "without stopping it (never approves pending actions).",
            "Folosire: /steer <instrucțiune> — îndrumă un răspuns în curs din conversația aceasta fără să-l "
            "oprească (nu aprobă niciodată acțiunile în așteptare)."))
    session = str(getattr(ctx.orch, "session_id", "") or "default")
    status, pending = steer_owner_session(session, instruction)
    if status == "queued":
        return (say(f"Delivered mid-turn guidance to the running turn ({pending} queued for the next step). "
                "Pending approvals still require your explicit decision.",
            f"Îndrumarea a ajuns la răspunsul în curs ({pending} la rând pentru pasul următor). Aprobările în "
            "așteptare au nevoie tot de hotărârea ta."))
    if status == "queue_full":
        return say("The running turn's steering inbox is full (32 messages waiting); wait for the next step.",
            "Răspunsul în curs are deja 32 de îndrumări în așteptare; așteaptă pasul următor.")
    return say("No turn is running in this conversation right now; send your message directly.",
        "Niciun răspuns nu este în curs în conversația aceasta; trimite direct mesajul.")


def _redirect(ctx: CommandContext) -> str:
    """H236 — a message for the answer that is being written: the model stops at once and goes on with
    it, in the same turn. Beside ``/steer``, which waits for the current step. It approves nothing."""
    from .turn_steer import redirect_owner_session

    if not ctx.principal.admin:
        return say("/redirect is an owner command — send it from the owner's channel or with an admin token.",
            "/redirect este o comandă a proprietarului — trimite-o de pe canalul proprietarului sau cu un jeton "
            "de administrator.")
    words = (ctx.args or "").strip()
    if not words:
        return say("Usage: /redirect <message> — the answer being written stops and goes on with your message. What was "
                "already done stays, and nothing is approved by it.",
            "Folosire: /redirect <mesaj> — răspunsul care se scrie se oprește și continuă cu mesajul tău. Ce s-a "
            "făcut deja rămâne, iar mesajul nu aprobă nimic.")
    status, cut = redirect_owner_session(str(getattr(ctx.orch, "session_id", "") or "default"), words)
    if status == "queued":
        return (say("The answer goes on with your message now.", "Răspunsul continuă acum cu mesajul tău.") if cut else
                say("A step is still running. The answer goes on with your message as soon as it ends.",
                    "Un pas încă rulează. Răspunsul continuă cu mesajul tău imediat ce se termină."))
    if status == "queue_full":
        return say("32 messages wait for that answer already, so this one was not sent. Use /cancel to end the answer.",
            "Deja așteaptă 32 de mesaje pentru răspunsul acela, așa că acesta nu a fost trimis. Cu /cancel îl oprești.")
    return say("No answer is being written in this conversation right now. Send your message as it is.",
        "Nu se scrie niciun răspuns în conversația aceasta acum. Trimite mesajul ca atare.")


async def _recap(ctx: CommandContext) -> str:
    """H441 — Hermes' ``/recap``: this conversation's last exchanges, rendered from the
    stored turns with no model call; tools a reply used show as a count. ``/recap 20``
    shows more exchanges (at most 50)."""
    orch = ctx.orch
    # A turn with no session of its own (a widget visitor, a webhook, an MCP caller)
    # runs on the owner's shared one: only the owner reads it back. An orchestrator
    # without the probe counts as shared (fail closed).
    probe = getattr(orch, "on_shared_session", None)
    shared = bool(probe()) if callable(probe) else True
    if shared and not ctx.principal.admin:
        return say("This conversation is the owner's: /recap reads it back only for the owner.",
            "Conversația aceasta este a proprietarului: /recap o recitește doar proprietarului.")
    memory = getattr(orch, "memory", None)
    session = getattr(orch, "session_id", None)
    if memory is None or not session:
        return say("There is no conversation here to recap yet.",
            "Nu este încă aici nicio conversație de recapitulat.")
    from agents.core.memory.recap import DEFAULT_EXCHANGES, render_recap

    arg = (ctx.args or "").strip()
    exchanges = int(arg) if arg.isascii() and arg.isdigit() and int(arg) > 0 else DEFAULT_EXCHANGES
    turns = await memory.get_history(session)
    # The /recap line itself is the conversation's newest turn: it is not recapped.
    parsed = CommandRegistry.parse(str(turns[-1].get("content", ""))) if turns else None
    if parsed and parsed[0] == "recap" and turns[-1].get("role") == "user":
        turns = turns[:-1]
    return render_recap(turns, exchanges=exchanges)["text"]


def _next_message(ctx: CommandContext, session):
    """Bind the model the next message here would run on, for a report that names it."""
    from . import session_runtime

    return session_runtime.peek(ctx.orch, channel=ctx.principal.channel, chat=ctx.principal.chat,
                                thread=ctx.principal.thread, session=session)


async def _context_meter(ctx: CommandContext):
    """H412 — what fills the window (``/context``), read from the compaction loop's own
    policy object (``context_meter``); the conversation is not changed."""
    from .context_meter import MeterUnavailable, breakdown, render

    orch = ctx.orch
    session = getattr(orch, "session_id", None)
    if not session or getattr(orch, "memory", None) is None:
        return say("There is no conversation here to measure yet.",
            "Nu este încă aici nicio conversație de măsurat.")
    if not callable(getattr(orch, "_compaction_policy", None)):
        return say("The context meter is not available on this hub.",
            "Măsurarea contextului nu este disponibilă pe acest hub.")
    try:
        with _next_message(ctx, session):
            meter = await breakdown(orch, str(session))
    except MeterUnavailable as exc:
        return say(f"The context meter could not run: {exc}.",
            f"Contextul nu a putut fi măsurat: {exc}.")
    return await _with_state(
        ctx, render(meter, expand=(ctx.args or "").strip().lower() in {"all", "full", "expand"}))


async def _compress(ctx: CommandContext) -> str:
    """H064 — ``/compress`` moves the conversation to a new session that starts with a
    summary of its older messages; ``--preview`` says what that would do, and what the next
    request does by itself (H412), and changes nothing."""
    from .context_meter import MeterUnavailable, breakdown, compress_report
    from .session_commands import ChangeRefused, compress_options, compress_preview

    try:
        preview, keep = compress_options(ctx.args or "")
    except ChangeRefused as exc:
        return exc.reply
    if not preview:
        return await _session_change(ctx)
    session = getattr(ctx.orch, "session_id", None)
    if not session or getattr(ctx.orch, "memory", None) is None:
        return say("There is no conversation here to measure yet.",
            "Nu este încă aici nicio conversație de măsurat.")
    if not callable(getattr(ctx.orch, "_compaction_policy", None)):
        return say("The context meter is not available on this hub.",
            "Măsurarea contextului nu este disponibilă pe acest hub.")
    try:
        with _next_message(ctx, session):
            report = compress_report(await breakdown(ctx.orch, str(session)))
    except MeterUnavailable as exc:
        return say(f"The context meter could not run: {exc}.",
            f"Contextul nu a putut fi măsurat: {exc}.")
    return await _with_state(ctx, f"{report}\n{await compress_preview(ctx.orch, str(session), keep)}")


async def _topic(ctx: CommandContext) -> str:
    from .session_commands import topic_command

    return await (_session_change(ctx) if ctx.args else topic_command(ctx))


#: H443: the board verbs that print a card's text, comments and what its worker reported
#: (``--json`` does so for ``list`` too). The others print titles and states.
_KANBAN_READS = frozenset({"show", "context", "runs", "log", "tail", "watch"})


def _kanban_prints_a_card(argv: list[str]) -> bool:
    """Judged by the verb, never by a word of the owner's own text (a comment, a title)."""
    words = iter(argv)
    for word in words:
        if word.startswith("--b") and "=" not in word:      # --board <slug>, or short for it
            next(words, None)
        elif not word.startswith("-"):
            return word in _KANBAN_READS or any(rest.startswith("--j") for rest in words)
    return False


async def _kanban(ctx: CommandContext) -> str:
    from .kanban.cli import execute_command

    try:
        argv = shlex.split(ctx.args or "")
    except ValueError:
        return "kanban: invalid quoted arguments"
    result = await execute_command(ctx.orch, argv, ctx.principal,
                                   session_id=getattr(ctx.orch, "session_id", None), owner_command=ctx)
    if result["ok"] and _kanban_prints_a_card(argv):
        note_outside_words()
    return result["output"]


async def _project(ctx: CommandContext) -> str:
    from .kanban.projects_cli import execute_command

    try:
        argv = shlex.split(ctx.args or "")
    except ValueError:
        return "project: invalid quoted arguments"
    result = await execute_command(ctx.orch, argv, ctx.principal,
                                   session_id=getattr(ctx.orch, "session_id", None), owner_command=ctx)
    if result["ok"] and next((word for word in argv if not word.startswith("-")), "") in {"discover", "repos"}:
        note_outside_words()                       # H443: the names of folders it found, not the owner's own words
    return result["output"]


def _personality(ctx: CommandContext) -> str:
    """H592 — Hermes' ``/personality``: switch this conversation's style preset.

    ``/personality`` lists presets and what is in force; ``<name>`` sets this
    conversation's preset; ``none`` runs it on the plain SOUL; ``default`` forgets the
    choice (follow the hub-wide default); ``global <name|none>`` sets or clears that
    default. ``<name> --once`` (or ``none --once``) is for the next message only (H076).
    Nothing here writes a SOUL file or a prompt version.
    """
    from . import safe_mode
    from .cognition import personality_presets as pp

    store = pp.default_store()
    session = getattr(ctx.orch, "session_id", None)
    usage = say("Usage: /personality [<name> [--once] | none [--once] | default | global <name|none>].",
        "Folosire: /personality [<nume> [--once] | none [--once] | default | global <nume|none>].")
    untouched = say("The SOUL and its version history are untouched.",
        "SOUL și istoricul versiunilor lui rămân neatinse.")
    words = (ctx.args or "").split()
    once = "--once" in words
    words = [word for word in words if word != "--once"]
    wanted = words[0].lower() if words else ""
    if once and wanted in ("", "list", "global", pp.DEFAULT, "reset"):
        return say(f"--once goes with a preset name or none; nothing changed. {usage}",
            f"--once merge cu un nume de personalitate sau cu none; nu s-a schimbat nimic. {usage}")
    suspended = safe_mode.enabled()
    if not wanted or wanted == "list":
        rows = []
        for preset in pp.catalog():
            state = " (blocked by the injection scan)" if preset.blocked else ""
            rows.append(f"- {preset.name} [{preset.source}]{state}")
        builtins = set(pp.BUILTIN_PRESETS)
        for name, why in pp.ignored_files().items():
            instead = "; the built-in is used" if name in builtins else ""
            rows.append(f"- {name}.md [owner file] (ignored: {why}{instead})")
        now, after = _personality_here(ctx, session), _personality_here(ctx, session, once=False)
        lines = [
            say(f"Personality here: {_personality_label(*now, ' — {}')}",
                f"Personalitatea de aici: {_personality_label(*now, ' — {}')}"),
            *([say(f"After it: {_personality_label(*after, ' — {}')}",
                f"După mesajul următor: {_personality_label(*after, ' — {}')}")] if now[1] == "once" else []),
            say(f"Hub-wide default: {store.get_global() or 'none'}",
                f"Implicit pentru tot hub-ul: {store.get_global() or 'none'}"),
            "Presets:", *rows,
            say(f"Add your own as {pp.presets_dir()}/<name>.md. {usage}",
                f"Adaugă-ți propria personalitate ca {pp.presets_dir()}/<nume>.md. {usage}"),
        ]
        if suspended:
            lines.insert(0, say("Safe mode is on: no personality overlay is applied (every turn runs on "
                            "the plain SOUL) and the choices below cannot be changed until the hub "
                            "restarts without safe mode.",
                "Modul sigur este pornit: nu se aplică nicio personalitate (se răspunde doar după SOUL), iar "
                "alegerile de mai jos nu pot fi schimbate până când hub-ul repornește fără modul sigur."))
        return "\n".join(lines)
    if suspended:
        safe_mode.note("personality_overlays")
        return (say("Safe mode is on: personality overlays are suspended and cannot be changed; "
                "nothing changed. Restart the hub without safe mode to use /personality.",
            "Modul sigur este pornit: personalitățile sunt suspendate și nu pot fi schimbate; nu s-a "
            "schimbat nimic. Repornește hub-ul fără modul sigur ca să folosești /personality."))
    if wanted == "global":
        target = words[1].lower() if len(words) > 1 else ""
        if target in (pp.NONE, pp.DEFAULT, "off"):
            store.set_global(None)
            return say(f"Hub-wide default personality cleared. {untouched}",
                f"Personalitatea implicită a hub-ului a fost scoasă. {untouched}")
        preset = pp.resolve(target)
        refusal = _personality_refusal(preset, target, usage)
        if refusal:
            return refusal
        store.set_global(preset.name)
        return (say(f"Hub-wide default personality is now {preset.name}; a conversation's own choice, "
                f"or its channel's, still wins. {untouched}",
            f"Personalitatea implicită a hub-ului este acum {preset.name}; alegerea unei conversații sau a "
            f"canalului ei are tot întâietate. {untouched}"))
    if not session:
        return say("There is no conversation here to set a personality for.",
            "Nu este aici nicio conversație căreia să-i alegi o personalitate.")
    if once:
        return _personality_once(session, wanted, usage)
    if wanted in (pp.NONE, "off"):
        store.set_session(session, pp.NONE)
        return (say(f"This conversation now runs on the plain SOUL, with no personality overlay. {untouched}",
            f"Conversația aceasta merge acum doar după SOUL, fără personalitate. {untouched}")
                + _personality_still_next(session))
    if wanted in (pp.DEFAULT, "reset"):
        store.set_session(session, None)
        follows = _personality_label(*_personality_here(ctx, session, once=False), " ({})")
        return (say(f"This conversation's personality choice is cleared; it follows {follows}. {untouched}",
            f"Alegerea acestei conversații a fost scoasă; urmează {follows}. {untouched}")
                + _personality_still_next(session))
    preset = pp.resolve(wanted)
    refusal = _personality_refusal(preset, wanted, usage)
    if refusal:
        return refusal
    store.set_session(session, preset.name)
    return (say(f"Personality for this conversation is now {preset.name} ({preset.source}) — from the next "
            f"reply. /personality none drops it. {untouched}",
        f"Personalitatea acestei conversații este acum {preset.name} ({preset.source}) — de la următorul "
        f"răspuns. /personality none o scoate. {untouched}") + _personality_still_next(session))


_PERSONALITY_SOURCES = {"once": "for your next message only", "session": "this conversation's choice",
                        "topic": "set for this topic", "chat": "set for this chat",
                        "channel": "set for this channel", "global": "the hub-wide default"}


def _personality_here(ctx: CommandContext, session, *, once: bool = True) -> tuple[str | None, str]:
    """H076 — the preset the next message here runs with and who chose it, resolved as its
    turn will. Without *once*: the message after that one."""
    from . import session_runtime
    from .cognition import personality_presets as pp

    with session_runtime.peek(ctx.orch, channel=ctx.principal.channel, chat=ctx.principal.chat,
                              thread=ctx.principal.thread, session=session, once=once):
        return pp.in_force(session)


def _personality_label(name: str | None, source: str, by: str) -> str:
    from .cognition import personality_presets as pp

    who, problem = known(_PERSONALITY_SOURCES.get(source, "")), pp.not_applied(name) if name else ""
    return (name or say("none (plain SOUL)",
        "niciuna (doar SOUL)")) + (say(f" (not applied: {problem})",
        f" (neaplicată: {problem})") if problem else "") + (by.format(who) if who else "")


def _personality_still_next(session) -> str:
    from .session_runtime import default_store

    once = default_store().get("once", session).get("personality")
    return say(f" Your next message still runs with {once}, set with --once.",
        f" Mesajul următor merge tot cu {once}, ales cu --once.") if once else ""


def _personality_once(session, wanted: str, usage: str) -> str:
    """H076 — a preset for the owner's next message only; the conversation's own is kept."""
    from .cognition import personality_presets as pp
    from .session_runtime import RuntimeChoiceError, default_store

    name = pp.NONE if wanted in (pp.NONE, "off") else wanted
    if name != pp.NONE:
        preset = pp.resolve(wanted)
        refusal = _personality_refusal(preset, wanted, usage)
        if refusal:
            return refusal
        name = preset.name
    try:
        default_store().update("once", session, personality=name)
    except (OSError, RuntimeChoiceError) as exc:
        return str(exc) if isinstance(exc, RuntimeChoiceError) else say("The choice could not be saved; nothing changed.",
            "Alegerea nu a putut fi salvată; nu s-a schimbat nimic.")
    return say(f"Your next message runs with personality {name}; after it this conversation is as it was.",
        f"Mesajul următor merge cu personalitatea {name}; după el, conversația este ca înainte.")


def _personality_refusal(preset, wanted: str, usage: str) -> str:
    if preset is None:
        return say(f"Unknown personality {wanted[:32]!r}; nothing changed. /personality lists them. {usage}",
            f"Personalitate necunoscută: {wanted[:32]!r}; nu s-a schimbat nimic. /personality le arată. "
            f"{usage}")
    if preset.blocked:
        return (say(f"The personality file {preset.name}.md was blocked by the injection scan; "
                "nothing changed. Edit the file and try again.",
            f"Fișierul personalității {preset.name}.md a fost blocat de verificarea de injecții; nu s-a "
            "schimbat nimic. Modifică fișierul și încearcă din nou."))
    return ""


def _bundles(ctx: CommandContext) -> str:
    """H026 — Hermes' ``/bundles``: the skill bundles, and how each is loaded into a turn."""
    from .skills import bundles
    from .skills.project_skills import turn_view

    loader = turn_view(getattr(ctx.orch, "skills", None))
    try:
        return bundles.list_reply((getattr(loader, "skills", None) or {}).values())
    except OSError:
        logger.warning("/bundles: the skill bundles could not be read", exc_info=True)
        return say("The skill bundles could not be read.",
            "Pachetele de abilități nu au putut fi citite.")


def _bundle(ctx: CommandContext) -> str:
    """H026 — ``/bundle <name> [instruction]``. The orchestrator loads the bundle into the
    owner's turn before the registry is asked (``Orchestrator._begin_bundle_load``); the
    registry answers only where no turn loads one (an alias, a surface without skills)."""
    return (say("/bundle <name> [instruction] loads every skill of a bundle into a conversation turn: "
            "send it as a message of its own. /bundles lists the bundles.",
        "/bundle <nume> [instrucțiune] încarcă într-un mesaj toate abilitățile unui pachet: trimite-o ca "
        "mesaj separat. /bundles arată pachetele."))


def _looser_note(approval_mode, orch, *, still: bool) -> str:
    """The agents whose own override lets them ask less than the global mode, or ""."""
    looser = approval_mode.looser_overrides(orch)
    if not looser:
        return ""
    names = ", ".join(f"{agent}: {mode}" for agent, mode in sorted(looser.items()))
    if still:
        return say(f"A per-agent override still asks less than this for: {names}. "
                   "Change one with the HUD's per-agent mode control.",
                   f"O excepție pe agent întreabă tot mai puțin decât atât, la: {names}. "
                   "Schimb-o din comutatorul agentului, în pagini.")
    return say(f"A per-agent override asks less than the global mode for: {names}.",
               f"O excepție pe agent întreabă mai puțin decât modul general, la: {names}.")


async def _approvals(ctx: CommandContext) -> str:
    """H484 — Hermes' ``/approvals``: show or set the approval dial (``autonomy.mode``).

    Bare shows the mode; ``auto``, ``ask`` or ``off`` sets it (Hermes' ``smart`` and
    ``manual`` are read as ``auto`` and ``ask``). Every position only adds asking — there
    is no word here that silences approvals, and ``off`` is the strictest position. The
    write is the audited one the admin route makes (``autonomy.mode.set_global_mode``);
    the owner is re-checked here, at the side-effect boundary, as well as by the tier.
    A reply states only what holds: the mode the live policy runs after the write."""
    import asyncio

    from .autonomy import mode as approval_mode

    usage = say(f"Usage: /approvals [{approval_mode.USAGE}]",
        f"Folosire: /approvals [{approval_mode.USAGE}]")
    current = approval_mode.global_mode(ctx.orch)
    words = (ctx.args or "").split()

    def recalled(still: bool) -> str:
        count = getattr(getattr(ctx.orch, "autonomy_queue", None), "recalled_waiting", None)
        try:
            waiting = int(count()) if callable(count) else 0
        except Exception:  # noqa: BLE001 — a count that cannot be read is not reported
            waiting = 0
        if not waiting:
            return ""
        if owner_language.of_the_pages() == owner_language.ROMANIAN:
            tasks = "O sarcină întoarsă de modul oprit te" if waiting == 1 else f"{waiting} sarcini întoarse de modul oprit te"
            return (f"{tasks} așteaptă" + (" încă" if still else "")
                    + ("; nu se reiau singure." if still else "."))
        tasks = "1 task" if waiting == 1 else f"{waiting} tasks"
        verb = ("is" if waiting == 1 else "are") + (" still" if still else "")
        return (f"{tasks} recalled by off {verb} waiting in your inbox"
                + ("; they do not resume by themselves." if still else "."))

    if words and words[0].lower() == "expire":
        from .approval_commands import expire_command

        return await expire_command(ctx, words[1:])
    if not words:
        lines = [say("Approval mode: ", "Mod de aprobare: ") + f"{current} — {known(approval_mode.meaning(current))}."]
        overrides = approval_mode.agent_modes(ctx.orch)
        if overrides:
            listed = ", ".join(f"{agent}: {mode}" for agent, mode in sorted(overrides.items()))
            lines.append(say(f"Per-agent overrides: {listed}.",
                f"Excepții pe agent: {listed}.")
                         + (say(" None applies while the global mode is off.",
                             " Nu se aplică niciuna cât timp modul general este oprit.") if current == "off" else ""))
        floor = approval_mode.floor_text(ctx.orch)
        if floor:
            lines.append(floor[0].upper() + floor[1:] + ".")
        rooms = approval_mode.room_modes(ctx.orch)
        if rooms:
            lines.append(say("Rooms that ask more: ",
                "Camere care întreabă mai mult: ") + ", ".join(f"{room}: {mode}" for room, mode in sorted(rooms.items())) + ".")
        looser = _looser_note(approval_mode, ctx.orch, still=False)
        if looser:
            lines.append(looser)
        if recalled(False):
            lines.append(recalled(False))
        from .autonomy.approval_contract import expiry_minutes, span

        limit = expiry_minutes(ctx.orch)
        if limit:
            lines.append(say(f"New requests expire unanswered after {span(limit * 60)} and then do not run "
                         "(/approvals expire).",
                f"Cererile noi fără răspuns expiră după {span(limit * 60)} și apoi nu rulează (/approvals expire)."))
        lines.append(say("No position turns approvals off: the kernel's owner-approval floor asks "
                     f"in every mode. {usage}",
            "Nicio poziție nu oprește aprobările: pragul de aprobare al nucleului întreabă în orice mod. "
            f"{usage}"))
        return "\n".join(lines)
    if not ctx.principal.admin:
        return say("Only the owner can change the approval mode; nothing changed.",
            "Doar proprietarul poate schimba modul de aprobare; nu s-a schimbat nimic.")
    wanted = approval_mode.parse_requested(words[0]) if len(words) == 1 else None
    if wanted is None:
        return say(f"{usage}\nApproval mode remains {current}; nothing changed.",
            f"{usage}\nModul de aprobare rămâne {current}; nu s-a schimbat nimic.")
    actor = f"{ctx.principal.channel}:{ctx.principal.sender or 'owner'}"
    try:
        result = await asyncio.to_thread(
            approval_mode.set_global_mode, ctx.orch, wanted, actor=actor, surface="chat")
    except approval_mode.ModeManaged as exc:      # G1: name the administrator's file
        return say("Approval mode remains ", "Modul de aprobare rămâne ") + f"{approval_mode.global_mode(ctx.orch)}; {exc}."
    except Exception:  # noqa: BLE001 — a store that refused the write: say what still holds
        logger.warning("/approvals: the mode could not be saved", exc_info=True)
        return (say(f"Approval mode remains {approval_mode.global_mode(ctx.orch)}; "
                "the requested value did not become effective.",
            f"Modul de aprobare rămâne {approval_mode.global_mode(ctx.orch)}; valoarea cerută nu s-a aplicat."))
    live = approval_mode.global_mode(ctx.orch)
    if live != wanted:
        return (say(f"Approval mode remains {live}; the requested value did not become effective: "
                f"the settings store holds {live} (another write, or a store that could not be "
                "read back). The stricter mode stays in force.",
            f"Modul de aprobare rămâne {live}; valoarea cerută nu s-a aplicat: setările salvate au {live} "
            "(altă scriere sau un depozit care nu a putut fi recitit). Rămâne modul mai strict."))
    lines = [say(f"Approval mode: {live} (persistent setting)", f"Mod de aprobare: {live} (setare păstrată)")
             + f" — {known(approval_mode.meaning(live))}."]
    if live == "off":
        lines.append(say("This is the strictest position, and no per-agent override loosens it: Nerva has "
                     "no position that turns approvals off. Work approved by anything but you (the "
                     "policy, the smart reviewer, a standing consent) returns to your inbox instead of "
                     "running, and waits there until you decide it — also after you leave off.",
            "Aceasta este poziția cea mai strictă și nicio excepție pe agent nu o slăbește: Nerva nu are o "
            "poziție care să oprească aprobările. Ce a fost aprobat de altcineva decât tine (politica, "
            "revizorul, un consimțământ permanent) se întoarce la tine în loc să ruleze și așteaptă "
            "hotărârea ta — și după ce ieși din modul oprit."))
    looser = _looser_note(approval_mode, ctx.orch, still=True)
    if looser:
        lines.append(looser)
    if result["was"] == "off" and live != "off" and recalled(True):
        lines.append(recalled(True))
    if not result["audited"]:
        lines.append(say("The change is in effect, but it could not be recorded in the audit log.",
            "Schimbarea se aplică, dar nu a putut fi scrisă în jurnalul de audit."))
    return "\n".join(lines)


_MEMORY_USAGE = "Usage: /memory pending | approve <id|all> | reject <id|all> [<reason>] | approval [on|off]"


def _memory_age(seconds) -> str:
    if not isinstance(seconds, (int, float)):
        return "?"
    if seconds < 3600:
        return f"{int(seconds // 60)} min"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h"
    return f"{int(seconds // 86400)} d"


def _import_waits(proposal: dict) -> str:
    """Why an approved imported fact is not in memory and is asked about again, or ""."""
    if not proposal.get("imported"):
        return ""
    outcome = str(proposal["operations"][0].get("outcome") or "")
    return {"memory_off": "memory is off", "refused": "the agent notes are full"}.get(outcome, "")


async def _memory(ctx: CommandContext) -> str:
    """``/memory``, and whether its answer shows words of a held write (H443)."""
    shown: list[str] = []
    reply = await _memory_reply(ctx, shown)
    if shown:
        note_outside_words()
        return reply
    return HubWords(reply)


async def _memory_reply(ctx: CommandContext, shown: list[str]) -> str:
    """H443 — Hermes' ``/memory pending | approve | reject | approval``: the memory writes the
    post-turn review (or a /refine) holds for the owner. Owner-only and DM-only: a group
    never reads or decides the owner's held facts, and a non-owner is refused here as well
    as by the tier. A decision goes through the same settle path as the HUD and the API
    (the proposal's own card, applied once); switching approval goes through the audited
    writer the route uses. A fact's text is shown only where it came from, or on the
    hub's own screen (the verbose notification rule); elsewhere, counts."""
    import asyncio

    from .action_origin import OPERATOR_TURN_CHANNELS
    from .learning import imported_memory
    from .learning import memory_proposals as mp
    from .learning.review_policy import STAGE_REASONS

    if not ctx.principal.admin:
        return say("Only the owner can read or decide held memory writes; nothing changed.",
            "Doar proprietarul poate citi sau hotărî scrierile de memorie reținute; nu s-a schimbat nimic.")
    if ctx.principal.scope != "dm":
        return (say("Held memory writes are the owner's: /memory answers only in a direct conversation "
                "with you, never in a group. Nothing was read or changed.",
            "Scrierile de memorie reținute sunt ale proprietarului: /memory răspunde doar într-o conversație "
            "directă cu tine, niciodată într-un grup. Nu s-a citit și nu s-a schimbat nimic."))
    orch = ctx.orch
    store = getattr(orch, "memory_proposals", None)
    words = (ctx.args or "").split()
    sub = words[0].lower() if words else "pending"
    if sub == "approval":
        if len(words) == 1:
            on = await asyncio.to_thread(mp.write_approval_required)
            return (say(f"Memory write approval is {'on' if on else 'off'}. It covers post-turn review, "
                    "/refine, the nightly reflection, the model's memory tool, remember requests from the "
                    "API or MCP, graph edits, consolidation, folder and Drive indexing, new message exports, "
                    "notes saved into the vault, situation awareness and the names a turn mentions. "
                    "Untrusted background proposals still need review when this is off.",
                f"Aprobarea scrierilor de memorie este {'on' if on else 'off'}. Ea acoperă revizuirea de după "
                "mesaj, /refine, reflecția de noapte, unealta de memorie a modelului, cererile de ținut minte "
                "prin API sau MCP, modificările hărții, consolidarea, indexarea dosarelor și a Drive-ului, "
                "exporturile de mesaje noi, notele salvate în vault, atenția la situație și numele pomenite "
                "într-un mesaj. Propunerile nesigure din fundal au nevoie de revizuire și când este oprită."))
        wanted = {"on": True, "off": False}.get(words[1].lower()) if len(words) == 2 else None
        if wanted is None:
            return known(_MEMORY_USAGE)
        actor = f"{ctx.principal.channel}:{ctx.principal.sender or 'owner'}"
        try:
            await asyncio.to_thread(mp.set_write_approval, wanted, audit=getattr(orch, "intent_log", None),
                                    actor=actor)
        except Exception:
            logger.warning("/memory approval: the gate could not be changed", exc_info=True)
            now = await asyncio.to_thread(mp.write_approval_required)
            return (say(f"Memory write approval stays {'on' if now else 'off'}: the change or its audit "
                    "record could not be saved.",
                f"Aprobarea scrierilor de memorie rămâne {'on' if now else 'off'}: schimbarea sau înregistrarea "
                "ei în audit nu a putut fi salvată."))
        now = await asyncio.to_thread(mp.write_approval_required)
        return say(f"Memory write approval is now {'on' if now else 'off'}.",
            f"Aprobarea scrierilor de memorie este acum {'on' if now else 'off'}.")
    if store is None:
        return say("Held memory writes are not available on this hub.",
            "Scrierile de memorie reținute nu sunt disponibile pe acest hub.")
    settle = getattr(orch, "settle_memory_proposals", None)
    if callable(settle):
        await settle()
    records = await asyncio.to_thread(store.list)
    waiting = [rec for rec in records if rec.get("status") in (mp.STATUS_PENDING, mp.STATUS_APPLYING)]
    if sub == "pending" and len(words) == 1:
        stats = await asyncio.to_thread(store.stats)
        if not waiting:
            lines = [say("No memory writes are waiting for you.",
                "Nicio scriere de memorie nu te așteaptă.")]
        else:
            lines = [say(f"{len(waiting)} memory write proposal(s) wait for you "
                     f"(oldest {_memory_age(stats.get('oldest_pending_age_s'))}):",
                f"{len(waiting)} propuneri de scriere în memorie te așteaptă (cea mai veche: "
                f"{_memory_age(stats.get('oldest_pending_age_s'))}):")]
        here = str(ctx.principal.channel or "").strip().lower()
        local = here in OPERATOR_TURN_CHANNELS
        current = str(getattr(orch, "session_id", "") or "default")
        for rec in waiting[:20]:
            ops = rec.get("operations") or []
            if rec.get("origin") in mp.DIRECT:
                lines.append(say(f"- {rec['id']}: {rec['origin']} ({rec['status']}). "
                             "Read the exact changes in Long-Term Memory before approving this ID.",
                    f"- {rec['id']}: {rec['origin']} ({rec['status']}). Citește schimbările exacte la Memorie de "
                    "lungă durată înainte de a aproba acest ID."))
                if local:
                    import json
                    shown.append(rec["id"])
                    for op in mp.public(rec)["operations"]:
                        lines.append("    " + json.dumps(op, ensure_ascii=True))
                continue
            why = STAGE_REASONS.get(str(rec.get("reason")), str(rec.get("reason") or "held"))
            lines.append(f"- {rec['id']}: {len(ops)} write(s), {why}"
                         + (say(" [approved, retrying]",
                             " [aprobată, se încearcă din nou]") if rec.get("status") == mp.STATUS_APPLYING else ""))
            if rec.get("imported"):
                if not local:
                    lines.append(say("    Read it and the file it came from in Long-Term Memory before approving this ID.",
                        "    Citește-o împreună cu fișierul din care vine, la Memorie de lungă durată, înainte de a "
                        "aproba acest ID."))
                    continue
                shown.append(rec["id"])
                lines.append(f"    {mp.TARGET_LABELS['memory']}: \u201c{' '.join(op['text'] for op in ops)}\u201d")
                lines += [f"    from {item['source']}: {item['file']}" for item in mp.public(rec)["imported"]]
                continue
            if local or rec.get("session_id") == current:
                shown.append(rec["id"])
                for op in ops[:12]:
                    text = " ".join(str(op.get("text") or "").split())
                    lines.append(f"    {mp.TARGET_LABELS.get(op.get('target'), op.get('target'))}: "
                                 f"\u201c{text[:80]}{'\u2026' if len(text) > 80 else ''}\u201d")
                if len(ops) > 12:
                    lines.append(say(f"    \u2026 and {len(ops) - 12} more; read them all in Long-Term Memory.",
                        f"    … și încă {len(ops) - 12}; citește-le pe toate la Memorie de lungă durată."))
        if len(waiting) > 20:
            lines.append(say(f"\u2026 and {len(waiting) - 20} more (Long-Term Memory in the HUD lists them all).",
                f"… și încă {len(waiting) - 20} (Memorie de lungă durată, în pagini, le arată pe toate)."))
        if stats.get("dropped_at_cap"):
            lines.append(say(f"{stats['dropped_at_cap']} held write(s) were not kept because the waiting "
                         "list was full.",
                f"{stats['dropped_at_cap']} scrieri reținute nu s-au păstrat, fiindcă lista de așteptare era "
                "plină."))
        if store.imports.get("error"):
            lines.append(say("What `nerva import` queued could not be read now (imports/imports.db in this profile's "
                         "data folder); none of it is in memory.",
                "Ce a pus `nerva import` în așteptare nu a putut fi citit acum (imports/imports.db din dosarul "
                "de date al acestui profil); nimic din asta nu este în memorie."))
        elif store.imports.get("waiting"):
            lines.append(say(f"{store.imports['waiting']} more imported fact(s) wait; they are listed as you decide these.",
                f"Încă {store.imports['waiting']} fapte importate așteaptă; apar pe măsură ce le hotărăști pe "
                "acestea."))
        if waiting:
            lines.append(say("Decide with /memory approve <id|all> or /memory reject <id|all> [reason].",
                "Hotărăște cu /memory approve <id|all> sau /memory reject <id|all> [motiv]."))
        if shown:
            lines.append(say("This conversation now holds the text above, so what Nerva would save from it waits for "
                         "you too. A new conversation (/new) does not.",
                "Conversația aceasta conține acum textul de mai sus, așa că și ce ar salva Nerva din ea te "
                "așteaptă. O conversație nouă (/new) nu."))
        from .approval_commands import literal

        return literal(ctx, "\n".join(lines))
    if (sub == "approve" and len(words) == 2) or (sub == "reject" and len(words) >= 2):
        from .approval_commands import responder_for
        from .autonomy.decision_reasons import normalize_reason, responder_scope

        approved = sub == "approve"
        try:
            # H065: why, kept on the held write's card with who said it.
            why_not = normalize_reason(" ".join(words[2:]) or None)
        except ValueError as exc:
            return say(f"Nothing changed: {exc}.",
                f"Nu s-a schimbat nimic: {exc}.")
        target = words[1]
        chosen = [rec["id"] for rec in waiting if rec.get("status") == mp.STATUS_PENDING] if target == "all" \
            else [target]
        if not chosen:
            return say("No memory writes are waiting for you; nothing changed.",
                "Nicio scriere de memorie nu te așteaptă; nu s-a schimbat nimic.")
        decide = getattr(orch, "decide_memory_proposal", None)
        if not callable(decide):
            return say("Held memory writes cannot be decided on this hub; nothing changed.",
                "Scrierile de memorie reținute nu pot fi hotărâte pe acest hub; nu s-a schimbat nimic.")
        by = f"{ctx.principal.channel}:{ctx.principal.sender or 'owner'}"
        lines = []
        individual = {rec["id"]: "direct writes individually" for rec in waiting if rec.get("origin") in mp.DIRECT}
        individual |= {rec["id"]: "imported facts one by one" for rec in waiting
                       if rec.get("origin") == imported_memory.ORIGIN}
        for pid in chosen[:mp.MAX_PENDING]:
            if approved and target == "all" and pid in individual:
                lines.append(f"- {pid}: still pending. Review and approve {individual[pid]}.")
                continue
            if not ctx.principal.admin:          # the owner, re-checked at the write
                return say("Only the owner can decide held memory writes.",
                    "Doar proprietarul poate hotărî scrierile de memorie reținute.")
            with responder_scope(responder_for(ctx.principal)):
                result = await (decide(pid, approved, by=by, reason=why_not) if why_not
                                else decide(pid, approved, by=by))
            reason = str(result.get("reason") or "")
            if reason == "unknown_proposal":
                lines.append(say(f"- {pid}: no such held write",
                    f"- {pid}: nu există o astfel de scriere reținută"))
            elif approved and result.get("applied"):
                lines.append(f"- {pid}: approved, {result.get('written', 0)} written")
            elif approved and result.get("status") == mp.STATUS_FAILED:
                proposal = result.get("proposal") or {}
                if proposal.get("origin") in mp.DIRECT:
                    outcome = proposal["operations"][0].get("outcome", "unknown")
                    lines.append(f"- {pid}: {outcome}. Check Long-Term Memory before trying again.")
                elif why := _import_waits(proposal):
                    lines.append(say(f"- {pid}: approved, nothing written ({why}); it still waits for you "
                                 "under a new ID (/memory pending)",
                        f"- {pid}: aprobată, dar nu s-a scris nimic ({why}); încă te așteaptă, sub un ID nou (/memory "
                        "pending)"))
                else:
                    lines.append(say(f"- {pid}: approved, nothing written (memory is off, or every fact was refused)",
                        f"- {pid}: aprobată, dar nu s-a scris nimic (memoria este oprită sau fiecare fapt a fost refuzat)"))
            elif not approved and result.get("status") == mp.STATUS_REJECTED:
                lines.append(say(f"- {pid}: rejected, nothing written",
                    f"- {pid}: respinsă, nu s-a scris nimic"))
            elif reason == "superseded":
                lines.append(f"- {pid}: not decided, {result.get('error')}")
            elif reason == "apply_incomplete":
                lines.append(say(f"- {pid}: approved, not written yet (a memory file was busy); it is retried",
                    f"- {pid}: aprobată, încă nescrisă (un fișier de memorie era ocupat); se încearcă din nou"))
            elif reason.startswith("not_pending:"):
                # Decided elsewhere first (the HUD, another command): say how, not "not decided".
                status = reason.split(":", 1)[1]
                done = {mp.STATUS_APPLIED: "approved and written", mp.STATUS_APPLYING: "approved, being written",
                        mp.STATUS_REJECTED: "rejected", mp.STATUS_EXPIRED: "expired",
                        mp.STATUS_FAILED: "check the outcome in Long-Term Memory"}.get(status, status or "closed")
                lines.append(f"- {pid}: already decided ({done})")
            else:
                lines.append(f"- {pid}: not decided ({reason or result.get('status') or 'unknown'})")
        return "\n".join(lines)
    return known(_MEMORY_USAGE)


def build_default_registry() -> CommandRegistry:
    from agents.core.session_verbs import USAGE as session_verbs_usage

    from . import command_fills
    from .agent_commands import agents_command
    from .blueprint_commands import blueprint_command, suggestions_command
    from .channel_directory_commands import channels_command, sethome_command
    from .checkpoint_commands import checkpoint_command
    from .diagnostic_commands import debug_command
    from .diff_commands import diff_command
    from .egress_commands import egress_command
    from .goal_commands import goal_command, subgoal_command
    from .heartbeat_commands import heartbeat_command
    from .identity_commands import profile_command, version_command
    from .learn_command import LEARN_USAGE, learn_command
    from .maintenance_commands import reload_mcp, reload_skills
    from .moa_commands import MOA_USAGE, moa_command
    from .plan_commands import plan_command
    from .platform_commands import platform_command
    from .process_commands import processes_command
    from .restart_command import restart_command
    from .review_command import review_command
    from .runtime_commands import MODEL_USAGE, REASONING_USAGE, model_command, reasoning_command
    from .session_background import command as background_command
    from .session_commands import insights_command
    from .session_loops import loop_command
    from .session_save import save_command
    from .update_commands import update_command
    from .verify.command import verify_command
    from .worktree_commands import delegations_command, worktree_command

    registry = CommandRegistry()
    registry.register(SlashCommand("help", "the commands you can use here", _help))
    registry.register(SlashCommand("commands", "browse or search commands, bundles and available skill shortcuts",
                                   _commands, usage="[<words>] [<page>]"))
    registry.register(SlashCommand("whoami", "your platform, scope, sender id, tier and the commands you can run",
                                   _whoami))
    registry.register(SlashCommand("status", "backend, agents, autonomy mode, e-stop and this conversation", _session_status))
    registry.register(SlashCommand("approvals", "show or set how much runs without asking (the approval mode)",
                                   _approvals, tier=ADMIN, usage="[auto|ask|off] | expire [30m|off]", literal=True))
    from .approval_commands import approve_command, deny_command

    registry.register(SlashCommand("approve", "list requests waiting for you, or read and approve one exactly",
                                   approve_command, tier=ADMIN, usage="[<id>] [<code>]", literal=True))
    registry.register(SlashCommand("deny", "refuse waiting requests; the reason goes back to what asked",
                                   deny_command, tier=ADMIN, usage="<id|all> [<reason>]", requires_args=True, literal=True))
    registry.register(SlashCommand("sessions", "the five most recent sessions, and this one; find, pin and archive others",
                                   _list_sessions, usage=session_verbs_usage))
    registry.register(SlashCommand("title", "show or rename this conversation", _rename,
                                   tier=ADMIN, usage="[<new name>]", free_text=True))
    registry.register(SlashCommand("new", "start a fresh conversation and save this one", _session_change,
                                   tier=ADMIN, usage="[<title>]"))
    registry.register(SlashCommand("reset", "same as /new", _session_change, tier=ADMIN, usage="[<title>]"))
    registry.register(SlashCommand("topic", "this chat topic's own conversation; /topic new starts another here",
                                   _topic, tier=ADMIN, usage="[new [<title>]]"))
    registry.register(SlashCommand("undo", "remove the last exchanges while preserving history", _session_change,
                                   tier=ADMIN, usage="[<N>]"))
    registry.register(SlashCommand("retry", "send your last message again for a new reply", _session_change,
                                   tier=ADMIN))
    registry.register(SlashCommand("branch", "copy this conversation into a new one and switch to it", _session_change,
                                   tier=ADMIN, usage="[--through <N>] [<title>]"))
    registry.register(SlashCommand("open", "switch to a saved conversation", _session_change, tier=ADMIN,
                                   usage="<title or ID>", requires_args=True))
    registry.register(SlashCommand("save", "save this conversation as a file, attached here when the chat takes files",
                                   save_command, tier=ADMIN))
    registry.register(SlashCommand("insights", "recent conversations, messages, tokens and models in total",
                                   insights_command, tier=ADMIN, usage="[<days>]"))
    registry.register(SlashCommand("recap", "this conversation's last exchanges, with no model call", _recap, usage="[<exchanges>]"))
    registry.register(SlashCommand("btw", "ask a side question about this conversation; nothing is added to it",
                                   _btw, usage="<question>", free_text=True))
    registry.register(SlashCommand("steer", "send mid-turn guidance to a running turn in this conversation",
                                   _steer, tier=ADMIN, usage="<instruction>"))
    registry.register(SlashCommand("redirect", "stop the answer being written here and go on with your message at once",
                                   _redirect, tier=ADMIN, usage="<message>"))
    registry.register(SlashCommand("usage", "cloud provider quota left, any 429 hold, and what this conversation used", _usage, tier=ADMIN))
    registry.register(SlashCommand("pause", "engage the emergency stop", _pause, tier=ADMIN, usage="[<reason>|off]"))
    registry.register(SlashCommand("stop", "engage the emergency stop and stop the reply being written in this chat", _pause,
                                   tier=ADMIN, usage="[<reason>]"))
    registry.register(SlashCommand("cancel", "stop the reply being written in this chat, and nothing else", _cancel))
    registry.register(SlashCommand("delete", "reply to an answer of Nerva's with this to delete it from the chat", _delete))
    registry.register(SlashCommand("queue", "messages that wait unsent in this chat; send, change or drop one", _queue,
                                   tier=ADMIN, usage="[send <N>|edit <N> <new words>|drop <N>|hold <message>|resume]", literal=True))
    registry.register(SlashCommand("resume", "lift the emergency stop", _resume_hub, tier=ADMIN))
    registry.register(SlashCommand("restart", "request a human-approved hub restart", restart_command,
                                   tier=ADMIN))
    registry.register(SlashCommand("jobs", "your scheduled jobs and whether the scheduler is alive", _jobs))
    registry.register(SlashCommand("remind", "arm a reminder: /remind <when> | <message>", _remind, tier=ADMIN, usage="<when> | <message>"))
    registry.register(SlashCommand("blueprint", "schedule a ready-made automation; a name alone asks for each value",
                                   blueprint_command, tier=ADMIN, usage="[<name> [<field=value> …] | set <field> <value> | done | cancel]",
                                   fills={"name": command_fills.blueprint_names}))
    registry.register(SlashCommand("suggestions", "automations Nerva suggests or an agent proposed; accept or dismiss each",
                                   suggestions_command, tier=ADMIN, usage="[accept <name> | dismiss <name>]",
                                   literal=True))
    registry.register(SlashCommand("voice", "spoken replies in this chat: off, voice-for-voice, or always", _voice, usage="[off|voice|always]"))
    registry.register(SlashCommand("verbose", "what a long turn shows in this chat: quiet, tools, or log", _verbose,
                                   tier=ADMIN, usage="[quiet|tools|log|default]"))
    registry.register(SlashCommand("personality", "switch this conversation's personality preset", _personality,
                                   tier=ADMIN, usage="[<name> [--once]|none [--once]|default|global <name|none>]",
                                   fills={"name": command_fills.personality_names}))
    registry.register(SlashCommand("model", "show or choose the model that answers here", model_command,
                                   tier=ADMIN, usage=MODEL_USAGE))
    registry.register(SlashCommand("moa", "ask several models one question; one of them writes the answer",
                                   moa_command, tier=ADMIN, usage=MOA_USAGE, fills={"preset": command_fills.committee_names}))
    registry.register(SlashCommand("reasoning", "how hard the model thinks here, and whether you see it",
                                   reasoning_command, tier=ADMIN, usage=REASONING_USAGE))
    registry.register(SlashCommand("learn", "draft a skill from this conversation, for you to edit and approve",
                                   learn_command, tier=ADMIN, usage=LEARN_USAGE, literal=True, free_text=True))
    registry.register(SlashCommand("refine", "review this conversation now for memories and skill changes", _refine, tier=ADMIN, usage="[<focus>]", free_text=True))
    registry.register(SlashCommand("memory", "memory writes waiting for your approval: pending, approve, reject, approval",
                                   _memory, tier=ADMIN, usage="pending | approve <id|all> | reject <id|all> [<reason>] | approval [on|off]",
                                   literal=True))
    registry.register(SlashCommand("bundles", "your skill bundles, and how to load one into a turn", _bundles,
                                   tier=ADMIN))
    registry.register(SlashCommand("bundle", "load every skill of a bundle into this turn (/<bundle> works too)",
                                   _bundle, tier=ADMIN, usage="<name> [<instruction>]",
                                   fills={"name": command_fills.bundle_names}))
    registry.register(SlashCommand("reload_skills", "rescan installed skills and report what changed",
                                   reload_skills, tier=ADMIN, aliases=("reload-skills",)))
    registry.register(SlashCommand("reload_mcp", "preview saved MCP config reload and confirm tool changes",
                                   reload_mcp, tier=ADMIN, aliases=("reload-mcp",),
                                   usage="[confirm <token>|cancel]"))
    registry.register(SlashCommand("debug", "save a private local diagnostic report", debug_command,
                                   tier=ADMIN))
    registry.register(SlashCommand("egress", "show local egress, proxy and credential status",
                                   egress_command, tier=ADMIN, usage="[status]"))
    registry.register(SlashCommand("diff", "show local unstaged, staged or HEAD changes",
                                   diff_command, tier=ADMIN,
                                   usage="[staged|all|session] [--stat] [--] <path>..."))
    registry.register(SlashCommand("version", "show the running Nerva version",
                                   version_command, aliases=("v",)))
    registry.register(SlashCommand("profile", "show the active profile and its data home",
                                   profile_command, tier=ADMIN))
    registry.register(SlashCommand("platform", "inspect channels or pause and resume a failing channel",
                                   platform_command, tier=ADMIN,
                                   usage="[list|show <name>|pause <name>|resume <name>]",
                                   fills={"name": command_fills.channel_names}))
    registry.register(SlashCommand("update", "request a human-approved update to the trusted target",
                                   update_command, tier=ADMIN, usage="[status]"))
    registry.register(SlashCommand("checkpoints", "checkpoint previews and approved owner operations",
                                   checkpoint_command, tier=ADMIN,
                                   usage="[status|list|diff|restore|prune|clear|clear-legacy]"))
    registry.register(SlashCommand("rollback", "list checkpoints or request an approved restore",
                                   checkpoint_command, tier=ADMIN, usage="[<checkpoint>]"))
    registry.register(SlashCommand("kanban", "manage your task boards", _kanban,
                                   tier=ADMIN, usage="<action> [<arguments>]",
                                   fills={"action": command_fills.kanban_verbs}))
    registry.register(SlashCommand("project", "manage your projects and folders", _project,
                                   tier=ADMIN, usage="<action> [<arguments>]",
                                   fills={"action": command_fills.project_verbs}))
    registry.register(SlashCommand("goal", "propose a goal for a work run; it waits for your approval",
                                   goal_command, tier=ADMIN,
                                   usage="<text> | status | pause | resume | stop [<run id>]"))
    registry.register(SlashCommand("subgoal", "add an acceptance criterion to the running goal",
                                   subgoal_command, tier=ADMIN,
                                   usage="[<run id>] <criterion> | remove <N> | clear"))
    registry.register(SlashCommand("plan", "plan mode: only reads run here, and the plan is saved as a file",
                                   plan_command, tier=ADMIN, usage="[<task>] | status | off"))
    registry.register(SlashCommand("loop", "repeat a prompt in this conversation on a cadence, or self-paced",
                                   loop_command, tier=ADMIN,
                                   usage="[<interval>] <prompt> [--times <N>] [--until <cond>] | status | pause | resume | stop"))
    registry.register(SlashCommand("proactive", "same as /loop", loop_command, tier=ADMIN,
                                   usage="[<interval>] <prompt> | status | pause | resume | stop"))
    registry.register(SlashCommand("bg", "run a local turn in the background and get its reply here",
                                   background_command, tier=ADMIN, usage="<instruction> | status | cancel"))
    registry.register(SlashCommand("agents", "what is running now: background tasks, sub-agents, jobs, approved work",
                                   agents_command, tier=ADMIN, usage="[stop <id>]"))
    registry.register(SlashCommand("processes", "programs an approved command left running in the background: read, stop or restart one",
                                   processes_command, tier=ADMIN, usage="[show <id>|stop <id>|restart <id>]"))
    registry.register(SlashCommand("heartbeat", "repeat a bounded prompt in this conversation",
                                   heartbeat_command, tier=ADMIN, aliases=("hb",),
                                   usage="every <interval> <prompt> [--times <N>] | status | pause | resume | clear"))
    registry.register(SlashCommand("sethome", "make this chat the home for Nerva's own Telegram messages",
                                   sethome_command, tier=ADMIN, usage="[off]"))
    registry.register(SlashCommand("channels", "name this chat so sends and jobs can deliver to it, or list the names",
                                   channels_command, tier=ADMIN, usage="[list] | name <name> | forget <name>"))
    registry.register(SlashCommand("context", "what fills the model's window in this conversation",
                                   _context_meter, tier=ADMIN, usage="[all]"))
    registry.register(SlashCommand("compress", "summarise the older messages and keep the last ones; the full conversation stays saved",
                                   _compress, tier=ADMIN, usage="[--preview] [--keep <N>]"))
    registry.register(SlashCommand("verify", "detect, save and run a project's test/build recipe; its evidence",
                                   verify_command, tier=ADMIN,
                                   usage="[status|detect|save|run [bootstrap|build|test|all]|start|stop|ledger] [<path>] "
                                         "| on-stop [failed|on|off] | coding [auto|on|off]"))
    # G18 — worktrees (H474), the read-only reviewer (H404), durable delegation results (H401).
    registry.register(SlashCommand("worktree", "work in a git worktree of your own, go on in one, list or reclaim them",
                                   worktree_command, tier=ADMIN,
                                   usage="new [<name>] [--from <base>] [--fetch] | use <name> | off | status | list | "
                                         "prune [--apply] [--max-age <h>] | remove <name> [--archive-ignored]"))
    registry.register(SlashCommand("review", "a read-only reviewer sub-agent reviews this conversation's work and diff",
                                   review_command, tier=ADMIN, usage="[--branch <name>] [--wait] [<focus>]"))
    registry.register(SlashCommand("delegations", "sub-agents that ran, and their results (each delivered once)",
                                   delegations_command, tier=ADMIN, usage="[list|collect|resume <id>]"))
    registry.register(SlashCommand("pet", "inspect, switch, scale or toggle your Petdex companion",
                                   _pet_command, tier=ADMIN,
                                   usage="[info|show|list|gallery|select <id>|scale <0.5..3>|roam [on|off]|overlay [on|off]|off|on|doctor]"))
    registry.register(SlashCommand("hatch", "generate Hatch-a-Pet candidate drafts or adopt one",
                                   _hatch_command, tier=ADMIN,
                                   usage="<concept prompt> | adopt <job_id> <draft_id> [<name>]"))
    registry.register(SlashCommand("skin", "list, inspect or switch the CLI terminal colour skin",
                                   _skin_command, tier=ADMIN,
                                   usage="[list|use <name>|set <name>|show [<name>]|reset]",
                                   fills={"name": command_fills.skin_names}))
    return registry


def _pet_store_for(orch):
    store = getattr(orch, "pets", None) if orch is not None else None
    if store is None:
        from .pets import PetStore

        store = PetStore()
    return store


async def _pet_command(ctx: CommandContext) -> str:
    from .pets import PetError, render_halfblock

    store = _pet_store_for(ctx.orch)
    parts = [p for p in (ctx.args or "").strip().split() if p]
    sub = parts[0].lower() if parts else "info"
    try:
        if sub in ("info", "show"):
            info = store.info(orch=ctx.orch)
            art = render_halfblock(info["current_cells"], ansi=False)
            return (
                f"Companion: {info['active_pet']['name']} ({info['active_id']}) · "
                f"state={info['agent_state']} ({info['vibe_reaction']}) · "
                f"enabled={info['enabled']} · scale={info['scale']}\n{art}"
            )
        if sub in ("gallery", "list"):
            gal = store.gallery()
            rows = [f"- {p['id']}: {p['name']} ({p['rarity']}, {p['vibe']})" + (" [active]" if p["active"] else "") for p in gal["pets"]]
            return "Petdex gallery:\n" + "\n".join(rows)
        if sub == "select" and len(parts) >= 2:
            res = store.select(parts[1])
            return f"Selected companion {res['pet']['name']} ({res['active_id']})."
        if sub == "scale" and len(parts) >= 2:
            res = store.set_scale(float(parts[1]))
            return f"Companion scale set to {res['scale']}x."
        if sub == "roam" and len(parts) >= 2:
            from .env_config import truthy

            on = truthy(parts[1])
            store.update_preferences(roam=on)
            return f"Companion roaming {'enabled' if on else 'disabled'}."
        if sub == "overlay" and len(parts) >= 2:
            from .env_config import truthy

            on = truthy(parts[1])
            store.update_preferences(overlay_enabled=on)
            return f"Companion overlay {'enabled' if on else 'disabled'}."
        if sub == "off":
            store.disable()
            return "Companion disabled."
        if sub == "on":
            store.enable()
            return "Companion enabled."
        if sub == "doctor":
            doc = store.doctor()
            return f"Pets doctor: ok={doc['ok']} · active={doc['active_id']} · protocol={doc['terminal_protocol']}"
        return "Usage: /pet [info|gallery|select <id>|scale <0.5..3>|roam on|off|overlay on|off|off|on|doctor]"
    except (PetError, ValueError) as exc:
        return f"Pet command refused: {exc}"


async def _hatch_command(ctx: CommandContext) -> str:
    from .pets import PetError

    store = _pet_store_for(ctx.orch)
    raw = (ctx.args or "").strip()
    if not raw:
        return "Usage: /hatch <concept prompt> | /hatch adopt <job_id> <draft_id> [name]"
    parts = raw.split()
    try:
        if parts[0].lower() == "adopt" and len(parts) >= 3:
            job_id, draft_id = parts[1], parts[2]
            name = " ".join(parts[3:]).strip()
            hatched = store.hatch_draft(job_id, draft_id, name=name)
            return f"Hatched and adopted {hatched['pet']['name']} ({hatched['pet']['id']})!"
        job = store.generate_drafts(raw)
        lines = [f"Hatch-a-Pet job {job['job_id']} ({job['image_backend']}) — 4 candidates ready:"]
        for d in job["drafts"]:
            lines.append(f"- {d['draft_id']} · {d['rarity']} · {d['vibe']}")
        lines.append(f"Adopt one with: /hatch adopt {job['job_id']} <draft_id> [name]")
        return "\n".join(lines)
    except PetError as exc:
        return f"Hatch refused: {exc.detail}"


async def _skin_command(ctx: CommandContext) -> str:
    from .skins import (
        SkinValidationError,
        get_active_skin,
        get_skin,
        list_skins,
        reset_active_skin,
        set_active_skin,
    )

    parts = [p for p in (ctx.args or "").strip().split() if p]
    if not parts or parts[0].lower() == "list":
        report = list_skins()
        rows = [
            f"{'*' if s['active'] else '-'} {s['name']} ({s['source']}) — {s['description']}"
            for s in report["skins"]
        ]
        return f"CLI skins (active: {report['active']}):\n" + "\n".join(rows)
    sub = parts[0].lower()
    if sub == "reset" and len(parts) == 1:
        chosen = reset_active_skin()
        return f"CLI skin reset to {chosen.name}."
    if sub == "show":
        target = get_skin(parts[1]) if len(parts) >= 2 else get_active_skin()
        if target is None:
            return f"Skin command refused: unknown skin {parts[1]!r}."
        return (
            f"Skin: {target.name} ({target.source}) — {target.description}\n"
            f"Prompt: {target.branding['prompt_symbol']} · Tool prefix: {target.tool_prefix} · "
            f"Accent: {target.colors['accent']}"
        )
    if sub in ("use", "set") and len(parts) >= 2:
        target_name = parts[1]
    elif len(parts) == 1 and sub not in ("use", "set", "help"):
        target_name = sub
    else:
        return "Usage: /skin [list|use <name>|set <name>|show [name]|reset]"
    try:
        chosen = set_active_skin(target_name)
    except (KeyError, SkinValidationError) as exc:
        return f"Skin command refused: {exc}"
    return f"Active CLI skin set to {chosen.name} ({chosen.description})."


async def _session_change(ctx: CommandContext) -> str:
    """A conversation change is made before the turn begins, by the door it came through;
    this answers where that did not happen."""
    change = getattr(ctx.orch, "_direct_session_command", None)
    if change is None:
        return say("Conversation change unavailable; nothing was applied.",
            "Schimbarea conversației nu este disponibilă; nu s-a aplicat nimic.")
    result = await change(f"/{ctx.name} {ctx.args}".strip(), ctx.principal.channel,
                          getattr(ctx.orch, "session_id", None))
    return result or say("Conversation change unavailable; nothing was applied.",
        "Schimbarea conversației nu este disponibilă; nu s-a aplicat nimic.")
