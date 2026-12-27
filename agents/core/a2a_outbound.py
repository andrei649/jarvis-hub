"""a2a_outbound.py — G14 / H562: call the owner's A2A peers as tools (Adopt lane slice 4).

The five client tools are Hermes's own (``plugins/platforms/a2a/tools.py`` with its
``protocol.py`` and ``security.py``, vendored under ``agents/vendor/hermes`` and run as they
are): ``a2a_discover``, ``a2a_call``, ``a2a_list``, ``a2a_history`` and ``a2a_orchestrate``.
This module is the Nerva side that decides whether and where they may reach:

* **Who.** Only peers the owner gave an outbound address (``A2ARegistry.set_outbound``). A
  tool call names a peer by id, name or its exact configured URL; it is resolved to the
  peer's id (or stored URL) before vendored code runs, so nothing the model writes becomes a
  request path. A sending call's card lists the resolved recipients (id and URL, ``*``
  expanded) and the approved run is refused if they changed.
* **Approval.** ``a2a_call`` and ``a2a_orchestrate`` send the owner's text off the box, so
  they are **gated** ToolRPC tools: a call lands as an approval card (the ToolRPC
  ``tool.rpc`` kernel check runs first) and runs only once approved. When it runs, this
  module asks the kernel for ``a2a.outbound`` (a DENY — halt, budget, loop — refuses it).
  ``a2a_discover`` sends nothing of the owner's and is ungated: it fetches only the Agent
  Card at a configured peer's stored address (the guard allows a GET of the two well-known
  card paths and nothing else); ``a2a_list`` and ``a2a_history`` read local transcripts.
* **E-stop.** While the emergency stop is engaged no tool reaches a peer.
* **Egress.** Every request goes through the compat ``urllib`` → compat ``httpx`` → the
  ``PluginHTTPClient`` of the ``a2a`` manifest: its allowlist is exactly the configured
  peers' hosts, SSRF resolution with IP pinning (``lan`` mode only for a peer the owner
  marked LAN, by IP literal), the breaker, the egress ledger and the kernel's
  ``plugin.egress`` hook. The request guard pins each request to the origin of a peer *this
  call* targets, refuses queries, re-reads the e-stop, and files transcripts per peer. A
  fan-out task refused at egress fails that peer only and is reported under ``refused``.
* **Keys.** Vendored code sees a handle (``nerva-a2a-peer:<id>``), never a token. The guard
  swaps it for the token in the secret store only on that peer's own origin; a handle on
  any other origin, a raw bearer value or another credential header refuses the call.
* **Taint.** What a peer answers is untrusted inbound content: the tools are registered
  ``untrusted_output``, every answer is filtered and framed by upstream's own
  ``security.wrap_inbound``, carries ``tainted: True`` and raises the turn's taint, so an
  action proposed after reading it queues for approval.

The vendored functions are synchronous: they run on a small executor of their own (four
threads, three calls at a time), never the loop's default one, with a deadline; a caller
that leaves abandons its worker at the next poll.

**Another Nerva** (H246, ``auth: signed``) answers when its owner has decided, not in the same
request. A call to one is therefore not run by the vendored client: ``a2a_sent.A2ASent`` signs it
with the shared secret, delivers it, asks for the answer later and gives it to the conversation
that asked. The approval, the kernel, the e-stop, the redaction, the egress client and the
transcripts are the same.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
import time
import weakref
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agents.core.a2a import (
    _CONTEXT_RE,
    MAX_ASKED,
    A2ARegistry,
    is_lan_host,
    peer_token_name,
    signature_holds,
    signed_headers,
    url_origin,
)
from agents.core.a2a_sent import ASK_SECONDS, MAX_ANSWER_BYTES, REQUEST_SECONDS, A2ASent, why_text

logger = logging.getLogger("jarvis.a2a.outbound")

KIND = "a2a.outbound"
EGRESS_IDENTITY = "a2a"
CREDENTIAL_HANDLE_PREFIX = "nerva-a2a-peer:"

TOOL_DISCOVER = "a2a_discover"
TOOL_CALL = "a2a_call"
TOOL_LIST = "a2a_list"
TOOL_HISTORY = "a2a_history"
TOOL_ORCHESTRATE = "a2a_orchestrate"
TOOLS = (TOOL_DISCOVER, TOOL_CALL, TOOL_LIST, TOOL_HISTORY, TOOL_ORCHESTRATE)
#: Tools that send the owner's text to a peer: gated, and asked of the kernel.
SENDING_TOOLS = frozenset({TOOL_CALL, TOOL_ORCHESTRATE})
#: Tools that reach the network at all (the e-stop and the guard apply).
NETWORK_TOOLS = frozenset({TOOL_DISCOVER, TOOL_CALL, TOOL_ORCHESTRATE})
#: Tools whose answer holds text a peer wrote.
PEER_TEXT_TOOLS = frozenset({TOOL_DISCOVER, TOOL_CALL, TOOL_ORCHESTRATE, TOOL_HISTORY, TOOL_LIST})

EXECUTOR_WORKERS = 4
MAX_CONCURRENT = 3
#: A whole call's budget: a card fetch plus a reply, or a fan-out.
CALL_DEADLINE_SECONDS = 95.0
QUEUE_WAIT_SECONDS = 10.0
MAX_TEXT_CHARS = 20_000

#: Headers that carry a credential, besides ``Authorization`` (refused outright).
_CREDENTIAL_HEADERS = frozenset({"x-api-key", "api-key", "x-subscription-token", "x-goog-api-key",
                                 "proxy-authorization", "cookie"})
_HANDLE_RE = re.compile(r"Bearer " + re.escape(CREDENTIAL_HANDLE_PREFIX) + r"(?P<peer>[^\s]{1,128})")

#: The line the adopted client puts before a reply.
_HEADER_RE = re.compile(r"\[[^\n\]]* · context (?P<context>[^\s\]]+)(?: · [a-z-]+)?\]\n")

_EXECUTOR = ThreadPoolExecutor(max_workers=EXECUTOR_WORKERS, thread_name_prefix="hermes-a2a")
_SLOTS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _slots(loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
    sem = _SLOTS.get(loop)
    if sem is None:
        sem = _SLOTS[loop] = asyncio.Semaphore(MAX_CONCURRENT)
    return sem


def _vendored():
    """The vendored modules (imported on first use; their loggers kept below WARNING)."""
    from agents.vendor.hermes.plugins.platforms.a2a import security, tools
    from agents.vendor.hermes_compat.plugin_ctx import _quiet_vendor_loggers

    _quiet_vendor_loggers()
    return tools, security


class _Refused(Exception):
    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def _refused(tool: str, reason: str, detail: str = "") -> dict:
    out = {"ok": False, "reason": reason, "tool": tool}
    if detail:
        out["detail"] = detail[:300]
    return out


def _text_arg(args: dict, *names: str) -> str:
    for name in names:
        value = args.get(name)
        if value:
            return str(value).strip()
    return ""


def _is_url(value: str) -> bool:
    return value.startswith(("http://", "https://"))


class A2AOutbound:
    """Runs the vendored A2A client tools for the owner's configured peers, governed."""

    def __init__(self, registry: Callable[[], A2ARegistry], *,
                 secret_broker: Callable[[], Any] = lambda: None,
                 kernel: Callable[[], Any] = lambda: None,
                 client: Callable[[], Any] | None = None,
                 home: Path | Callable[[], Path] | None = None,
                 sent_path: str | Path | None = None,
                 deadline_seconds: float = CALL_DEADLINE_SECONDS) -> None:
        self._registry = registry
        self._secret_broker = secret_broker
        self._kernel = kernel
        self._client = client
        self._home = home
        self._deadline = float(deadline_seconds)
        self.sent = A2ASent(self._signed_request, self._peers, path=sent_path, keep=self._keep_answer)
        self._own: set[asyncio.Future] = set()       # the owner's own messages that wait for their answer

    # ── who a call may reach ─────────────────────────────────────────────────

    def _peers(self) -> list[dict]:
        try:
            return list(self._registry().outbound_peers())
        except Exception as exc:
            logger.warning("a2a peers unreadable (type=%s)", type(exc).__name__)
            return []

    @staticmethod
    def _one_peer(peers: list[dict], ref: str) -> dict:
        """A peer by id, by name, or by its exact configured URL. A URL with any other path,
        a query or a fragment is not a peer: the model cannot choose what is requested."""
        if _is_url(ref):
            found = [p for p in peers if ref.rstrip("/") == p["url"].rstrip("/")]
            if not found:
                raise _Refused("peer_not_configured")
        else:
            found = [p for p in peers if p["peer_id"] == ref] or \
                [p for p in peers if p.get("name") == ref]
        if len(found) != 1:
            raise _Refused("unknown_peer" if not found else "ambiguous_peer")
        return found[0]

    def resolve(self, tool: str, args: dict, peers: list[dict] | None = None) -> tuple[dict, list[dict]]:
        """``(args as vendored code gets them, the peers this call may reach)``.

        A peer reference is replaced by the peer id (call) or the stored URL (discover). A
        sending call carries ``recipients`` (id and URL of each peer, ``*`` resolved): the
        approval card shows them, and the approved run is refused if they changed since."""
        peers = self._peers() if peers is None else peers
        args = dict(args or {})
        targets: list[dict]
        if tool == TOOL_CALL:
            agent = _text_arg(args, "agent", "agent_name", "name")
            if not agent:
                return args, []         # upstream answers the missing argument itself
            peer = self._one_peer(peers, agent)
            for alias in ("agent_name", "name"):
                args.pop(alias, None)
            args["agent"] = peer["peer_id"]
            targets = [peer]
        elif tool == TOOL_ORCHESTRATE:
            capability = _text_arg(args, "capability")
            if not capability:
                return args, []
            targets = [p for p in peers
                       if capability == "*" or capability in (p.get("capabilities") or [])]
            if not targets:
                raise _Refused("no_peer_with_capability")
        elif tool == TOOL_DISCOVER:
            ref = _text_arg(args, "url", "agent")
            if not ref:
                return args, []
            peer = self._one_peer(peers, ref)
            args = {"url": peer["url"]}
            return args, [peer]
        else:
            return args, peers          # a2a_list / a2a_history: local only
        recipients = [{"peer_id": p["peer_id"], "url": p["url"]}
                      for p in sorted(targets, key=lambda p: p["peer_id"])]
        if "recipients" in args and args["recipients"] != recipients:
            raise _Refused("recipients_changed")
        args["recipients"] = recipients
        return args, targets

    def preflight(self, tool: str) -> Callable[[dict], dict]:
        """ToolRPC preflight: resolve at the card, re-check at the approved run."""
        def _preflight(args: dict) -> dict:
            from agents.core.tool_rpc import ToolRPCValidationError

            try:
                resolved, _targets = self.resolve(tool, args)
            except _Refused as refusal:
                raise ToolRPCValidationError(refusal.reason) from None
            return resolved
        return _preflight

    @staticmethod
    def _config(peers: list[dict]) -> dict:
        """The ``a2a_agents`` view vendored code reads: handles, never tokens."""
        agents = {}
        for p in peers:
            entry = {"url": p["url"], "timeout": int(p.get("timeout") or 60),
                     "capabilities": list(p.get("capabilities") or [])}
            if p.get("tenant"):
                entry["tenant"] = p["tenant"]
            entry["auth"] = ({"type": "bearer", "token": CREDENTIAL_HANDLE_PREFIX + p["peer_id"]}
                             if p.get("auth") == "bearer" else {})
            agents[p["peer_id"]] = entry
        return {"a2a_agents": agents}

    # ── the request guard (compat urllib) ────────────────────────────────────

    def _token(self, peer_id: str) -> str | None:
        broker = self._secret_broker()
        if broker is None:
            return None
        name = peer_token_name(peer_id)
        try:
            result = broker.inject(broker.reference(name), approved=True)
        except Exception:
            return None
        return result.get("text") if name in (result.get("injected") or []) else None

    def _guard(self, targets: list[dict], peers: list[dict]):
        from agents.core import estop
        from agents.vendor.hermes_compat.a2a_shared import note_peer
        from agents.vendor.hermes_compat.urllib import GuardRefused

        allowed = {url_origin(p["url"]): p for p in targets}
        by_id = {p["peer_id"]: p for p in peers}

        def guard(method: str, url: str, headers: dict) -> dict:
            # The e-stop is read at every request, so a running fan-out stops with it.
            if estop.is_engaged():
                raise GuardRefused("estop_engaged")
            origin = url_origin(url)
            peer = allowed.get(origin)
            if peer is None:
                raise GuardRefused("origin_not_allowed")
            if is_lan_host(origin[1]) and not peer.get("allow_lan"):
                raise GuardRefused("lan_not_allowed")
            parts = urlsplit(url)
            if parts.query or parts.fragment or "\\" in url:
                raise GuardRefused("query_not_allowed")
            if method.upper() != "POST":
                # A GET is only ever the peer's own Agent Card, under its configured path:
                # nothing the model writes becomes part of a request.
                base = urlsplit(peer["url"]).path.rstrip("/")
                if parts.path not in {base + "/.well-known/agent-card.json",
                                      base + "/.well-known/agent.json"}:
                    raise GuardRefused("path_not_allowed")
            note_peer(peer["peer_id"])
            out = {}
            for key, value in dict(headers or {}).items():
                low = str(key).lower()
                if low == "authorization":
                    match = _HANDLE_RE.fullmatch(str(value))
                    if match is None:
                        raise GuardRefused("credential_not_a_handle")
                    owner = by_id.get(match.group("peer"))
                    if owner is None or owner.get("auth") != "bearer" \
                            or url_origin(owner["url"]) != origin:
                        raise GuardRefused("credential_for_another_origin")
                    token = self._token(owner["peer_id"])
                    if not token:
                        raise GuardRefused("credential_unavailable")
                    out[key] = f"Bearer {token}"
                elif low in _CREDENTIAL_HEADERS:
                    raise GuardRefused("credential_header_not_allowed")
                else:
                    out[key] = value
            return out

        return guard

    def _redact(self, text: str) -> str:
        broker = self._secret_broker()
        if broker is not None:
            text = broker.redact(text)
        from agents.core.security.scanner import SecretScanner

        return SecretScanner().redact(text)

    def _home_dir(self) -> Path:
        if callable(self._home):
            return Path(self._home())
        if self._home is not None:
            return Path(self._home)
        from agents.core.paths import data_path

        return Path(data_path("a2a_hermes"))

    def _egress_client(self) -> Any:
        if self._client is not None:
            return self._client()
        from agents.core.http_client import PluginHTTPClient

        return PluginHTTPClient.for_plugin(EGRESS_IDENTITY)

    def _kernel_denial(self, tool: str, targets: list[dict], args: dict, actor: str) -> str | None:
        from agents.core.kernel import Action, Verdict, kernel_enabled

        kernel = self._kernel()
        if kernel is None or not kernel_enabled():
            return None
        from agents.core.action_origin import current_action_origin

        message = _text_arg(args, "message", "text", "task")
        decision = kernel(Action(
            kind=KIND, agent=actor or "jarvis",
            title=f"A2A {tool} to {', '.join(p['peer_id'] for p in targets)}"[:200],
            payload={"tool": tool, "peers": [p["peer_id"] for p in targets],
                     "message_chars": len(message), "args_keys": sorted(args)},
            origin=current_action_origin()))
        return decision.reason or "denied" if decision.verdict is Verdict.DENY else None

    # ── another Nerva (H246) ─────────────────────────────────────────────────

    def _reachable(self) -> list[str]:
        """Every address the egress client may dial: the peers', and those the owner gave for answers."""
        try:
            told = [target["url"] for target in self._registry().callbacks().values()]
        except Exception:  # noqa: BLE001 - as unreadable as the peers
            told = []
        return [p["url"] for p in self._peers()] + told

    async def _post(self, url: str, body: bytes, headers: dict, *, allow_lan: bool) -> tuple[int, dict]:
        """One POST through the guarded client. ``(0, …)`` when there is no answer that can be read."""
        from agents.core import estop
        from agents.core.plugin_gate import set_dynamic_domains

        if estop.is_engaged():
            return 0, {"error": "estop_engaged"}
        if is_lan_host(url_origin(url)[1]) and not allow_lan:
            return 0, {"error": "lan_not_allowed"}
        set_dynamic_domains(EGRESS_IDENTITY, self._reachable())
        client = self._egress_client()
        try:
            response = await client.post(url, content=body, headers=headers, timeout=REQUEST_SECONDS)
            answer = response.json() if len(response.content) <= MAX_ANSWER_BYTES else None
            return response.status_code, answer if isinstance(answer, dict) else {}
        except Exception as exc:  # noqa: BLE001 - every failure on the way means "not now"
            logger.info("a2a: no answer from %s (type=%s)", url_origin(url)[1], type(exc).__name__)
            return 0, {}
        finally:
            await client.close()

    async def _signed_request(self, peer: dict, path: str, body: bytes, key: str) -> tuple[int, dict]:
        """One signed POST to a path of the peer's own address."""
        secret = await asyncio.to_thread(self._token, peer["peer_id"])
        if not secret:
            return 0, {"error": "credential_unavailable"}
        headers = {**signed_headers(str(peer.get("known_as") or ""), secret, body), **({"Idempotency-Key": key} if key else {})}
        return await self._post(peer["url"].rstrip("/") + path, body, headers, allow_lan=bool(peer.get("allow_lan")))

    async def call_back(self, target: dict, peer_id: str, body: bytes) -> bool:
        """Tell a peer what became of its task, at the address its owner asked for (H121). Whether it arrived."""
        status, _answer = await self._post(target["url"], body, signed_headers(peer_id, str(target.get("secret") or ""), body),
                                           allow_lan=bool(target.get("allow_lan")))
        return 200 <= status < 300

    def hear(self, known_as: str, body: bytes, signature: str, *, timestamp: str | None, nonce: str | None) -> int | None:
        """What another Nerva tells by itself about tasks of this hub. None unless it is signed with the secret of a
        peer that knows this hub as *known_as*."""
        if not nonce or not timestamp:
            return None
        for peer in self._peers():
            if peer.get("auth") != "signed" or peer.get("known_as") != known_as or not signature_holds(
                    self._token(peer["peer_id"]) or "", body, signature, timestamp=timestamp, nonce=nonce):
                continue
            try:
                said = json.loads(body)["tasks"]
            except (ValueError, TypeError, KeyError, RecursionError):
                return 0
            return self.sent.hear(peer["peer_id"], said) if isinstance(said, dict) and len(said) <= MAX_ASKED else 0
        return None

    async def watch(self, tasks: Any = None) -> None:
        """While the hub runs: deliver and ask (:meth:`A2ASent.check`), and tell the peers that want to be told."""
        while True:
            await asyncio.sleep(ASK_SECONDS / 4)
            try:
                if outbound_enabled():
                    await self.sent.check()
                    if tasks is not None:
                        await tasks.sweep(self.call_back)
            except Exception:  # noqa: BLE001 - the next look comes in a moment
                logger.warning("the tasks between this hub and its peers could not be looked after", exc_info=True)

    def _in_scope(self, work: Callable[[Any, Any], Any]) -> Any:
        """Run *work(protocol, security)* of the vendored code with this hub's home and redactor."""
        from agents.vendor.hermes.plugins.platforms.a2a import protocol, security
        from agents.vendor.hermes_compat import a2a_shared

        home = self._home_dir()
        home.mkdir(parents=True, exist_ok=True)
        with a2a_shared.bound_scope(a2a_shared.A2AScope(config={}, home=home, redact=self._redact)):
            return work(protocol, security)

    def _keep(self, peer_id: str, context: str, role: str, text: str, ident: str) -> None:
        from agents.vendor.hermes_compat.a2a_shared import note_peer

        def write(protocol: Any, _security: Any) -> None:
            note_peer(peer_id)
            protocol.persist_message(context, role, text, ident)
        self._in_scope(write)

    def _keep_answer(self, peer_id: str, context: str, text: str, ident: str) -> None:
        self._keep(peer_id, context, "agent", self._redact(text), ident)

    def asked_in(self, card: int) -> None:
        """The chat of this turn, which asked for the call that *card* waits for."""
        from agents.core.subagents import conversation_origin

        self.sent.asked_in(card, conversation_origin())

    # ── a message to one peer, or to several (H562) ──────────────────────────

    def _outgoing(self, args: dict) -> tuple[str, str]:
        """The text without credentials, and the conversation it goes on with."""
        text = self._in_scope(lambda _protocol, security: security.redact_outbound(_text_arg(args, "message", "text", "task")))
        context = _text_arg(args, "context_id", "contextId")
        return text, context if _CONTEXT_RE.fullmatch(context) else ""

    async def _give(self, peer: dict, text: str, context: str, agent: str, **row: Any) -> tuple[dict, dict]:
        """A task for another Nerva: its row, and what to say about it now."""
        sent = await self.sent.send(peer, text, context_id=context, agent=agent, **row)
        await asyncio.to_thread(self._keep, peer["peer_id"], sent["context_id"], "user", text, sent["key"])
        name, thread = sent["peer"], sent["context_id"]
        said = {"waiting": f"{name} has the task (context {thread}). Its owner decides whether it is answered.",
                "sending": f"{name} cannot be reached now. The task is sent again until it is there, for a day at most (context {thread}).",
                }.get(sent["state"])
        if said is None:
            return sent, {"ok": False, "reason": "not_taken", "text": f"{name} did not take the task. {why_text(sent.get('why') or '')}"}
        return sent, {"ok": True, "text": f"{said} The answer comes into this conversation. a2a_history reads it by the context."}

    async def _send(self, tool: str, args: dict, targets: list[dict], peers: list[dict]) -> dict:
        """The approved message. Each peer has a row of its own, all under the number of the card, so that the answers
        come back together, one can be cancelled alone, and no peer can answer in the name of another."""
        from agents.core.tool_rpc import running_card

        text, context = self._outgoing(args)
        card = running_card()
        row = {"origin": self.sent.origin_of(card), "card": card}
        places = asyncio.Semaphore(MAX_CONCURRENT)

        async def one(peer: dict) -> dict:
            if peer.get("auth") == "signed":
                return (await self._give(peer, text, context, _text_arg(args, "remote_agent"), **row))[1]
            key = self.sent.begin(peer, text, context_id=context, **row)
            call = {"agent": peer["peer_id"], "message": text, **({"context_id": context} if context else {})}
            return await self.sent.run(key, self._answered(TOOL_CALL, call, [peer], peers, places))

        async def chosen(group: list[dict]) -> dict:
            """``first`` and ``best``: the adopted client chooses one reply of several."""
            named = {"peer_id": ",".join(p["peer_id"] for p in group), "name": ", ".join(p.get("name") or p["peer_id"] for p in group)}
            return await self.sent.run(self.sent.begin(named, text, context_id=context, **row),
                                       self._answered(tool, {**args, "message": text}, group, peers, places))

        # Each call ran in a task of its own: what it read is marked here, in the turn that asked.
        from agents.core.security.recall_taint import mark_turn_recall_tainted

        if tool == TOOL_CALL:
            answer = await one(targets[0])
            if answer.get("tainted"):
                mark_turn_recall_tainted()
            return {**{key: value for key, value in answer.items() if key not in ("reply", "context_id")},
                    "tool": tool, "peers": [targets[0]["peer_id"]]}
        groups = [[peer] for peer in targets]
        if _text_arg(args, "mode").lower() in ("first", "best"):
            groups = [[p] for p in targets if p.get("auth") == "signed"] + [g for g in [[p for p in targets if p.get("auth") != "signed"]] if g]
        answers = await asyncio.gather(*(one(group[0]) if len(group) == 1 else chosen(group) for group in groups))
        out: dict[str, Any] = {"ok": any(answer.get("ok") for answer in answers), "tool": tool, "peers": [p["peer_id"] for p in targets]}
        replies = [{"peer": ",".join(p["peer_id"] for p in group), "ok": bool(answer.get("ok")),
                    "text": str(answer.get("text") or why_text(str(answer.get("reason") or "")))}
                   for group, answer in zip(groups, answers, strict=True)]
        out["replies"] = replies
        out["text"] = "\n".join([f"Orchestrated '{_text_arg(args, 'capability')}' to {len(targets)} peer(s):",
                                 *(line for reply in replies for line in (f"\n--- {reply['peer']} ---", reply["text"]))])
        if refused := sorted({answer["detail"] for answer in answers if answer.get("reason") == "egress_refused"}):
            out["refused"] = refused
        if any(answer.get("tainted") for answer in answers):
            out.update(tainted=True, taint_source=f"a2a:{','.join(out['peers'])}"[:120])
            mark_turn_recall_tainted()
        if not out["ok"]:
            out["reason"] = "peer_error"
        return out

    async def _answered(self, tool: str, args: dict, targets: list[dict], peers: list[dict], places: asyncio.Semaphore) -> dict:
        async with places:
            return await self._run_vendored(tool, args, targets, peers)

    async def ask(self, peer_id: str, text: str, *, agent: str = "", context_id: str = "") -> dict:
        """The owner's own message to a peer, from the page or the terminal: its row. There is no card, for it is the
        owner who asks. A call that answers in the same request goes on after this returns."""
        from agents.core import estop

        peers = self._peers()
        try:
            peer = self._one_peer(peers, peer_id)
        except _Refused as refusal:
            raise ValueError(refusal.reason) from None
        if estop.is_engaged():
            raise ValueError("estop_engaged")
        if self._kernel_denial(TOOL_CALL, [peer], {"message": text}, "owner"):
            raise ValueError("kernel_denied")
        text, context = self._outgoing({"message": text, "context_id": context_id})
        if peer.get("auth") == "signed":
            return (await self._give(peer, text, context, agent))[0]
        key = self.sent.begin(peer, text, context_id=context)
        call = {"agent": peer["peer_id"], "message": text, **({"context_id": context} if context else {})}
        work = asyncio.ensure_future(self.sent.run(key, self._run_vendored(TOOL_CALL, call, [peer], peers)))
        self._own.add(work)
        work.add_done_callback(lambda done: (self._own.discard(done), done.cancelled() or done.exception()))
        return self.sent.row(key) or {}

    # ── one call ─────────────────────────────────────────────────────────────

    async def run(self, tool: str, args: dict, *, actor: str = "jarvis") -> dict:
        if tool not in TOOLS:
            return _refused(tool, "tool_not_allowed")
        if tool in NETWORK_TOOLS:
            from agents.core import estop

            if estop.is_engaged():
                return _refused(tool, "estop_engaged")
        peers = self._peers()
        try:
            args, targets = self.resolve(tool, args, peers)
        except _Refused as refusal:
            return _refused(tool, refusal.reason)
        if tool in SENDING_TOOLS and targets:
            denied = self._kernel_denial(tool, targets, args, actor)
            if denied:
                return _refused(tool, "kernel_denied", denied)
        if tool in SENDING_TOOLS and targets and _text_arg(args, "message", "text", "task"):
            try:
                return await self._send(tool, args, targets, peers)
            except ValueError as exc:            # too many messages that are not over yet
                return _refused(tool, str(exc))
        return await self._run_vendored(tool, args, targets, peers)

    async def _run_vendored(self, tool: str, args: dict, targets: list[dict], peers: list[dict]) -> dict:
        vendored_tools, security = _vendored()
        handler = getattr(vendored_tools, tool)
        from agents.vendor.hermes_compat import a2a_shared, httpx, urllib

        home = self._home_dir()
        home.mkdir(parents=True, exist_ok=True)
        scope = a2a_shared.A2AScope(config=self._config(targets), home=home, redact=self._redact)
        loop = asyncio.get_running_loop()
        deadline = time.monotonic() + self._deadline
        sem = _slots(loop)
        try:
            await asyncio.wait_for(sem.acquire(), timeout=QUEUE_WAIT_SECONDS)
        except TimeoutError:
            return _refused(tool, "busy")
        try:
            client = None
            if tool in NETWORK_TOOLS and targets:
                from agents.core.plugin_gate import set_dynamic_domains

                set_dynamic_domains(EGRESS_IDENTITY, self._reachable())
                client = self._egress_client()
            with httpx.bound_egress(client, loop, deadline=deadline) as call, \
                    a2a_shared.bound_scope(scope), urllib.bound_guard(self._guard(targets, peers)):
                if client is None:
                    call.policy_block = "no_network_for_this_tool"
                ctx = contextvars.copy_context()
                work = loop.run_in_executor(_EXECUTOR, ctx.run, handler, args)
                try:
                    text = await asyncio.wait_for(work, timeout=max(0.0, deadline - time.monotonic()))
                except TimeoutError:
                    call.abandon()
                    return _refused(tool, "timeout")
                except asyncio.CancelledError:
                    call.abandon()
                    raise
                except Exception as exc:
                    if call.policy_block and client is not None:
                        return _refused(tool, "egress_refused", call.policy_block)
                    return _refused(tool, "tool_error", type(exc).__name__)
        finally:
            sem.release()
        if client is not None and call.policy_block:
            logger.info("a2a %s refused at egress (%s)", tool, call.policy_block)
            return _refused(tool, "egress_refused", call.policy_block)
        # A fan-out task refused at egress fails that peer only; each refusal is reported.
        refused = sorted({c.policy_block for c in call.children if c.policy_block})
        return self._answer(tool, str(text or ""), targets, security, refused)

    def _answer(self, tool: str, text: str, targets: list[dict], security: Any,
                refused: list[str] | None = None) -> dict:
        # A peer may echo a credential back: redact before anything is shown or kept.
        text = self._redact(text[:MAX_TEXT_CHARS])
        ids = [p["peer_id"] for p in targets]
        failed = text.startswith(("Error:", "All peers failed"))
        out: dict[str, Any] = {"ok": not failed, "tool": tool}
        if failed:
            out["reason"] = "peer_error"
        if refused:
            out["refused"] = refused
        if tool in PEER_TEXT_TOOLS:
            label = ",".join(ids) or "unknown"
            # A peer's answer gets upstream's own inbound framing (injection markers defanged,
            # labelled as a remote agent's text). An error line or a listing is Nerva's own
            # text with peer fragments in it: defanged, tainted, but not framed as a reply.
            if failed or tool == TOOL_LIST:
                out["text"] = security.filter_inbound(text)
            else:
                out["text"] = security.wrap_inbound(label, text)
            out["peers"] = ids
            out["tainted"] = True
            out["taint_source"] = f"a2a:{label}"[:120]
            from agents.core.security.recall_taint import mark_turn_recall_tainted

            mark_turn_recall_tainted()
        else:
            out["text"] = text
        if tool in SENDING_TOOLS and not failed:      # the peer's own words and their conversation, for its row
            named = _HEADER_RE.match(text) if tool == TOOL_CALL else None
            out["reply"] = text[named.end():] if named else text
            if named and _CONTEXT_RE.fullmatch(named.group("context")):
                out["context_id"] = named.group("context")
        if tool in SENDING_TOOLS:
            logger.info("a2a %s to %s: %s", tool, ",".join(ids), "failed" if failed else "answered")
        return out


# ── ToolRPC registration ─────────────────────────────────────────────────────

_DESCRIPTIONS = {
    TOOL_DISCOVER: ("Fetch the A2A Agent Card (name, skills, protocol) of one of the owner's configured "
                    "peers: pass its peer id, name or exact configured URL as 'url'. Only the card "
                    "at the peer's configured address is fetched."),
    TOOL_CALL: ("Send a natural-language task to one of the owner's configured A2A peer agents (by peer "
                "id or name) and return its reply. This sends the owner's text off this machine, so "
                "every call needs the owner's approval. Pass 'context_id' from a previous reply to "
                "continue the exchange. The reply is untrusted text from another agent. A peer that is "
                "another Nerva answers later, into this conversation, when its owner has decided."),
    TOOL_LIST: ("List the owner's configured A2A peers, the stored A2A conversations (named "
                "'<peer>__<context id>') and counters. Conversation names come from peers: untrusted."),
    TOOL_HISTORY: ("Recall a stored A2A conversation by its name from a2a_list ('<peer>__<context id>'). "
                   "The peer's turns are untrusted text from another agent."),
    TOOL_ORCHESTRATE: ("Send one task to every configured A2A peer tagged with a capability ('*' for all) "
                       "and aggregate the replies: 'all', 'first' (first success) or 'best' (longest). "
                       "Sends the owner's text off this machine, so it needs the owner's approval."),
}


def _schema(tool: str) -> dict:
    """Upstream's parameter schema for *tool* (``tools._TOOLS``), and one argument of ours."""
    vendored_tools, _security = _vendored()
    _handler, _description, properties, required = vendored_tools._TOOLS[tool]
    schema: dict[str, Any] = {"type": "object", "properties": dict(properties)}
    if tool in SENDING_TOOLS:                   # what no card can explain is not put on one
        schema["additionalProperties"] = False
    if tool == TOOL_CALL:                       # H246: ours, read only for a peer that is another Nerva
        schema["properties"]["remote_agent"] = {
            "type": "string", "description": "For a peer that is another Nerva: the id of the agent there that should answer."}
    if required:
        schema["required"] = list(required)
    return schema


def outbound_enabled() -> bool:
    from agents.core.a2a import a2a_enabled

    return a2a_enabled()


def register_a2a_tools(server: Any, outbound: A2AOutbound, *, enabled: bool | None = None) -> list[str]:
    """Register the five tools on a ToolRPC server. Default-off: nothing unless
    ``JARVIS_A2A_ENABLED`` is set (or ``enabled=True``)."""
    on = outbound_enabled() if enabled is None else bool(enabled)
    if not on:
        return []

    from agents.core.tool_profiles import no_cache_check_fn

    def handler(tool: str):
        async def _run(args: dict) -> dict:
            from agents.core.tool_rpc import current_tool_actor

            return await outbound.run(tool, args, actor=current_tool_actor() or "jarvis")
        return _run

    @no_cache_check_fn          # read from memory: a peer added now is offered on the next turn
    def has_peer() -> bool:
        return bool(outbound._peers())

    for tool in TOOLS:
        # H294: with no peer to reach, the tools that reach one are withheld from the model.
        available = has_peer if tool in NETWORK_TOOLS else None
        if tool in SENDING_TOOLS:
            # Sends the owner's text off the box: every call is an approval card.
            server.register_tool(
                tool, handler(tool), gated=True, description=_DESCRIPTIONS[tool],
                input_schema=_schema(tool), untrusted_output=True, max_result_bytes=64_000,
                capability_id=f"tool:{tool}", preflight=outbound.preflight(tool), available=available,
                on_queued=outbound.asked_in)
        else:
            # discover reads a peer's public card; list/history read local transcripts
            # (upstream appends them only while a gated call runs).
            server.register_tool(
                tool, handler(tool), gated=False, description=_DESCRIPTIONS[tool],
                input_schema=_schema(tool), untrusted_output=tool in PEER_TEXT_TOOLS,
                max_result_bytes=64_000, capability_id=f"tool:{tool}", risk="read_only", available=available)
    return list(TOOLS)


__all__ = [
    "A2AOutbound", "CREDENTIAL_HANDLE_PREFIX", "EGRESS_IDENTITY", "KIND", "NETWORK_TOOLS",
    "SENDING_TOOLS", "TOOLS", "outbound_enabled", "register_a2a_tools",
]
