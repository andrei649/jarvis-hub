"""The owner's yes to code that the model wrote, and where that code runs (H305, H540).

The Action Kernel answers a script with "ask the owner". This is that question: a card that holds the whole code and
names the place, the image and what of this computer the code is given. In a kept session the yes covers later code of
the same conversation for as long as that session lives, and no longer; a session that ended, for whatever reason,
needs a new one. Without sessions it covers the one script. The approved code runs as the conversation that asked,
with the tools it had then.

The owner may name a declared SSH machine in ``llm.execute_code_target``. Code then runs in a container there
(``remote_kernel``) and nowhere else. The machine has to be a usable execution target for the agent, by the rules of
``target_config`` and the policy row of ``targets``, and each piece of code is written to the hash-chained record of
targets like a terminal command.

The card is of a tool of its own that nobody is offered and nobody can call: only this module files it, so what it
says of the place is the hub's word, never the model's.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import unicodedata
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any

from .capability_manifests import RollbackContract
from .remote_kernel import LIFETIME, Machine
from .sandbox_invocation import DEFAULT_LIFETIME_SECONDS, InvocationRefused
from .session_kernels import KernelKey
from .tool_profiles import PRINCIPAL_GUEST
from .tool_rpc import AskedInstead, ToolRPCValidationError, checking_a_card, running_card

logger = logging.getLogger("jarvis.code_requests")

SETTING = "llm.execute_code_target"
#: The tool of the card. ``visible`` hides it from everybody but :meth:`CodeRequests.ask`.
CARD = "execute_code_run"
CAPABILITY = "terminal.exec"
HERE = "this computer"
SESSION, ONCE = "session", "once"
_FILING: ContextVar[bool] = ContextVar("nerva_files_code_card", default=False)
#: What a card holds beside the code: what it was asked for, and must still be when it runs.
_TERMS = {"place": str, "account": str, "image": str, "given": str, "conversation": str, "covers": str,
          "seconds": int, "idle_seconds": int}
_MOST_WAITING = 200
_UNSEEN = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co"})


@dataclass(frozen=True)
class _Asked:
    """Whose code it is. Of this process only: a restart ends the conversation's sessions as well."""

    invocation: Any = field(repr=False)
    principal: Any = field(repr=False)


def _refuse(reason: str, detail: str) -> ToolRPCValidationError:
    return ToolRPCValidationError(reason, detail=f"{detail} Nothing ran.")


class CodeRequests:
    def __init__(self, server: Any, *, settings: Callable[[str, object], object], registry: Callable[[], Any], image: str,
                 cell_seconds: float, idle_seconds: float, queue: Callable[[], Any]) -> None:
        self._server, self._settings, self._registry, self._cards = server, settings, registry, queue
        self.image, self.cell_seconds, self.idle_seconds = image, int(cell_seconds), int(idle_seconds)
        self._waiting: dict[KernelKey, int] = {}
        self._asked: dict[int, _Asked] = {}
        self._run: Callable[[Any, Any, dict], Awaitable[dict]] | None = None
        self._filing = asyncio.Lock()

    # ── where ────────────────────────────────────────────────────────────────

    def chosen(self) -> str:
        """The machine the owner named, or "" for this computer. Read at each call."""
        value = self._settings(SETTING, "")
        return value if isinstance(value, str) else "?"

    def machine(self, agent: str, *, record: str = "") -> Machine:
        """The machine as it may be used now, or the reason why not. *record* writes the question down."""
        from .environments.ssh_transport import SshTransport
        from .environments.target_config import TargetConfigError, refusal
        from .environments.targets import DENY
        from .remote_checkpoint import _host_mark

        name = self.chosen()
        if "@sha256:" not in self.image:
            raise _refuse("remote_code_image_missing", "Code on another machine needs llm.execute_code_image, an image with its "
                          "digest, and a restart of Nerva after it was set.")
        try:
            why = refusal(name, agent)
            row = self._registry().snapshot(name)
        except (TargetConfigError, ValueError) as exc:
            raise ToolRPCValidationError(getattr(exc, "reason", "target_config_invalid"), detail=str(exc)) from None
        if why is not None:
            raise ToolRPCValidationError(why.reason, detail=str(why))
        if row is None or row.backend != "ssh":
            raise _refuse("target_not_ssh", f"{SETTING} names {name}, which is not a machine declared for SSH. Leave it empty to "
                          "run code on this computer.")
        try:
            transport = SshTransport.from_env()
            host = transport.host_for(name)
        except (OSError, TypeError, ValueError):
            host = None
        if host is None:
            raise _refuse("ssh_target_not_declared", f"This hub declares no usable SSH machine named {name}.")
        if record and self._registry().authorize(name, agent, CAPABILITY, correlation_id=record).outcome == DENY:
            raise _refuse("target_denied", f"The execution target {name} does not take this.")
        limit = row.limits.timeout_s
        mark = hashlib.sha256(json.dumps([_host_mark(host), self.image, limit]).encode()).hexdigest()
        return Machine(name=name, account=f"{host.user}@{host.hostname}:{host.port}", mark=mark, transport=transport, seconds=limit)

    def terms(self, invocation: Any, *, machine: Machine | None, covers: str, image: str, given: str) -> dict[str, Any]:
        """What the card says beside the code."""
        return {"place": HERE if machine is None else machine.name, "account": "" if machine is None else machine.account,
                "image": image, "given": given, "conversation": invocation.session_id, "covers": covers,
                "seconds": min(self.cell_seconds, machine.seconds or self.cell_seconds) if machine else self.cell_seconds,
                "idle_seconds": self.idle_seconds}

    # ── the question ─────────────────────────────────────────────────────────

    @staticmethod
    def admit(invocation: Any, code: str) -> str:
        """The code as a card can show it. What nobody could see on it is refused."""
        if invocation.principal == PRINCIPAL_GUEST:
            raise _refuse("owner_only", "Code needs the owner's yes, and only the owner's own conversations may ask for it.")
        code = code.replace("\r\n", "\n")
        if any(unicodedata.category(char) in _UNSEEN for char in code if char not in "\n\t"):
            raise _refuse("code_not_showable", "The code holds a character that a request to the owner could not show, such as one without "
                          "width. Write it as an escape, for example \\u200b, and call again.")
        return code

    async def ask(self, invocation: Any, principal: Any, code: str, terms: Mapping[str, Any]) -> AskedInstead:
        """Put it to the owner. One card at a time waits for a conversation."""
        async with self._filing:
            whose = KernelKey.from_invocation(invocation)
            card = self._waiting.get(whose)
            if card is not None and self._open(card):
                return AskedInstead({"ok": False, "reason": "approval_required", "tool": CARD, "task_id": card, "detail":
                                     f"The owner has not answered request {card} for code of this conversation yet. This call was not "
                                     "added to it."})
            token = _FILING.set(True)
            try:
                answer = await self._server.handle({"tool": CARD, "args": {"code": code, **terms}}, actor=invocation.agent)
            finally:
                _FILING.reset(token)
            card = answer.get("task_id")
            if type(card) is int and card > 0:
                self._waiting[whose], self._asked[card] = card, _Asked(invocation, principal)
                for kept in (self._waiting, self._asked):
                    while len(kept) > _MOST_WAITING:
                        kept.pop(next(iter(kept)))
            return AskedInstead(answer)

    def _open(self, card: int) -> bool:
        """Whether that request still waits, or was accepted and has not run to its end."""
        try:
            task = self._cards().get(card)
        except Exception:
            logger.warning("a waiting request for code could not be read", exc_info=True)
            return True                                # no second card on top of one that may still wait
        from .autonomy.queue import approval_is_pending

        return task is not None and (approval_is_pending(task) or task.status in ("deferred", "approved", "running"))

    # ── the card ─────────────────────────────────────────────────────────────

    @staticmethod
    def _preflight(args: dict) -> dict:
        if not (_FILING.get() or checking_a_card()) or set(args) != {"code", *_TERMS} or any(
                type(args[name]) is not kind for name, kind in _TERMS.items()) or type(args["code"]) is not str or not args["code"].strip():
            raise ToolRPCValidationError("invalid_args")
        return args

    @staticmethod
    def _classify(args: dict) -> dict:
        """The card stands for everything on it but the code, which runs as the card has it."""
        bound = json.dumps({name: args[name] for name in _TERMS}, sort_keys=True)
        # A label is short; the card says the account in full in its rows.
        where = args["place"] + (f" ({args['account']})" if 0 < len(args["account"]) <= 60 else "")
        kept = " and keep a session there for later code of this conversation" if args["covers"] == SESSION else ""
        return {"class": "code." + hashlib.sha256(bound.encode()).hexdigest()[:56], "notice": f"run this code in a container on {where}{kept}"}

    async def _approved(self, args: dict) -> dict:
        from .action_origin import bind_action_origin, reset_action_origin

        asked = self._asked.pop(running_card() or 0, None)
        if asked is None:
            raise _refuse("conversation_unknown", "Nerva was started again since this was asked, so the conversation it belongs to is not "
                          "open any more. Ask again.")
        now = time.time()
        invocation = replace(asked.invocation, issued_at=now, expires_at=now + DEFAULT_LIFETIME_SECONDS)
        try:                                          # H672: whoever asked may still use the tool
            invocation.check_live("execute_code")
        except InvocationRefused as refused:
            raise _refuse(refused.reason, "The agent or chat that asked for this may not run code now.") from None
        token = bind_action_origin(invocation.origin)
        try:
            return await self._run(invocation, asked.principal, args)
        finally:
            reset_action_origin(token)

    async def _execute(self, args: dict) -> dict:
        try:
            return await self._approved(args)
        except ToolRPCValidationError as refused:
            return {"ok": False, "reason": refused.reason, "detail": refused.detail}

    @staticmethod
    def unchanged(args: Mapping[str, Any], terms: Mapping[str, Any]) -> None:
        """Refuse a card whose terms are not those of this moment."""
        if {name: args[name] for name in _TERMS} != dict(terms):
            raise _refuse("request_changed", "The place, the image, a limit or what the code is given is not what the approved request says. "
                          "Ask again.")

    def register(self, run: Callable[[Any, Any, dict], Awaitable[dict]]) -> None:
        self._run = run
        properties = {name: {"type": "string" if kind is str else "integer"} for name, kind in {"code": str, **_TERMS}.items()}
        self._server.register_tool(
            CARD, self._execute, gated=True, capability_id=f"tool:{CARD}", preflight=self._preflight, classifier=self._classify,
            description="The request to run code that the model wrote. Nerva files it itself; it is not offered.",
            input_schema={"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties},
            visible=_FILING.get, untrusted_output=True, parallel_safe=False, risk="sensitive",
            rollback=RollbackContract(mode="implementation_specific", description=(
                "The container keeps nothing once it ends. What a called tool wrote is undone only as that tool allows.")))

    def note(self) -> str:
        """What the model is told beside the description of the tool."""
        there = (f" It runs in a container on the owner's machine {self.chosen()[:64]}, not on this computer: no project folder and no "
                 "variables of this computer are there.") if self.chosen() else ""
        return (there + " The owner may be asked for a yes before code runs, once for each session that is kept; do not repeat the call "
                "while a request waits.")


def card_rows(args: Mapping[str, Any]) -> list[tuple[str, str]]:
    """All that the card approves, one ``(name, text)`` a line; the code is last."""
    minutes = max(1, int(args.get("idle_seconds") or 0) // 60)
    where = str(args.get("place") or "")
    elsewhere = where != HERE
    covers = ("later code of the same conversation, without another question, until the session ends: after "
              f"{minutes} minutes without use, " + (f"{LIFETIME // 3600} hours at most, " if elsewhere else "")
              + "or when it is reset or Nerva stops") if args.get("covers") == SESSION else "this code, once"
    return [
        ("runs on", f"{where} ({args.get('account')})" if args.get("account") else where),
        ("in", f"a closed container without network, {args.get('seconds')} seconds for each piece of code"),
        ("image", str(args.get("image") or "")),
        ("conversation", str(args.get("conversation") or "")),
        ("is given", str(args.get("given") or "")),
        ("may call", "the tools of this conversation. One that needs your approval still asks you"
                     + ("; what the tools answer goes to that machine" if elsewhere else "")),
        ("your yes covers", covers),
        ("code", str(args.get("code") or "")),
    ]


__all__ = ["CARD", "CodeRequests", "HERE", "ONCE", "SESSION", "SETTING", "card_rows"]
