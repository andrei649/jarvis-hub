"""trace_export.py — finished turns as OpenTelemetry traces: to a file, or to a collector (H282).

Off as shipped, and then nothing here opens a connection. When the owner switches it on and names
a collector, a share of the turns is sent there as OTLP over HTTP (JSON, ``POST <address>/v1/traces``).
No package is needed.

What a trace holds is a fixed list of names and numbers (``trace_history.row_of``): never a denylist.
The question and the answer go along only with ``trace_export_content`` = ``text``, each masked first
(stored secrets, credentials, personal numbers, cards, phones, addresses) and cut to
``trace_export_max_chars`` after. A text that cannot be checked is left out.

A turn that only this computer may read (a strictly local agent, ``NERVA_STRICT_LOCAL``, held history;
``memory.local_hold``) never leaves it: it goes to a collector on this computer alone, without its
words. Bank figures and private notes leave no trace at all (``Orchestrator._complete_llm_turn``).

Bounds: a share of the turns decided from the trace's id, so a turn is whole or absent; then at most
:data:`PER_MINUTE` a minute; at most :data:`QUEUED` waiting, the oldest dropped first. A failed send is
tried once more and then dropped; the turn itself is in ``trace_history``. Every request is authorized
by the Action Kernel (``plugin.egress``) and is a row in the network ledger as ``trace-export``.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import ipaddress
import json
import logging
import math
import re
import time
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from agents.core.http_client import PluginEgressError, PluginTimeouts, RequiredEgressHTTPClient

from .trace_history import TRACE_HISTORY, plain, row_of

logger = logging.getLogger("jarvis.trace_export")

CATEGORY = "observability"
PLUGIN = "trace-export"
PATH = "/v1/traces"
CONTENT = ("none", "text")
MAX_CHARS = 4000
PER_MINUTE = 60
QUEUED = 256
BATCH = 32
#: Seconds: how long turns are gathered into one request, and the wait before the second try.
GATHER = 2.0
AGAIN = 1.0
#: Seconds for one whole request; the client's own limits are for each step of it.
WHOLE = 15.0
#: Seconds the hub's stop gives to what waits.
CLOSING = 2.0
MAX_ANSWER = 64 * 1024
_CUT = "…"
#: A phone number as people write it, with its country (+40 722 123 456, 0040-722-123-456) or without
#: (0722.123.456, (021) 312 34 56). ``PIIScanner`` knows the unbroken and the American forms.
_PHONE = re.compile(r"(?<![\w.+])(?:(?:\+|00)[1-9]\d{0,2}|\(?0[1-9]\d{1,2})(?:[ .()/-]{0,3}\d){6,12}(?!\w)")


# ── the settings ─────────────────────────────────────────────────────────────────


def _here(host: str) -> bool:
    """Whether *host* can only be this computer. A name that merely resolves to it is not."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def endpoint_problem(value: Any) -> str | None:
    if value == "":
        return None
    if not isinstance(value, str) or len(value) > 500 or value != value.strip() or not value.isascii() or not value.isprintable():
        return "expected the collector's address, or empty"
    try:
        parts = urlsplit(value)
        host, _port = parts.hostname or "", parts.port
    except ValueError:
        return "expected the collector's address, such as https://collector.example/otlp"
    if parts.scheme not in ("http", "https") or not host:
        return "expected the collector's address, such as https://collector.example/otlp"
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        return ("an address without a user name, a password, ? or #; store a key under Secrets and "
                "name it in trace_export_key_name")
    if parts.scheme == "http" and not _here(host):
        return "http only for a collector on this computer (127.0.0.1 or localhost); use https for any other"
    return None


def setting_problem(key: str, value: Any) -> str | None:
    """Why *value* cannot be ``observability.<key>``; the kind of the value is checked already."""
    problem = None
    if key == "trace_export_endpoint":
        problem = endpoint_problem(value)
    elif key == "trace_export_sample_rate" and not 0 <= value <= 1:
        problem = "expected a share from 0 (none) to 1 (every turn)"
    elif key == "trace_export_max_chars" and (type(value) is not int or not 0 <= value <= MAX_CHARS):
        problem = f"expected a whole number from 0 to {MAX_CHARS}"
    elif key == "trace_export_environment" and value and (len(value) > 64 or plain(value) != value):
        problem = "expected one word of letters, digits, . _ - such as home, or empty"
    elif key == "trace_export_key_name" and value:
        from agents.core.secret_refs import HANDLE
        from agents.core.security.secret_broker import SecretBroker

        if len(value) > 128 or not HANDLE.fullmatch(SecretBroker.reference(value)):
            problem = "expected the name of a stored secret, not the secret itself"
        elif plain(value) != value:
            problem = "this looks like a key. Store it under Secrets and write its name here"
    return f"{key}: {problem}" if problem else None


@dataclass(frozen=True)
class Config:
    enabled: bool = False
    endpoint: str = ""
    rate: float = 0.1
    content: str = "none"
    max_chars: int = 500
    environment: str = ""
    key_name: str = ""

    @property
    def host(self) -> str:
        return (urlsplit(self.endpoint).hostname or "") if self.endpoint else ""

    @property
    def stays_here(self) -> bool:
        return _here(self.host)

    @property
    def url(self) -> str:
        base = self.endpoint.rstrip("/")
        return base if base.endswith(PATH) else base + PATH


def config(orch: Any) -> Config:
    """The settings in force. One that does not pass its own check counts as the closed choice."""
    def read(key: str, shipped: Any) -> Any:
        value = orch.get_setting(f"{CATEGORY}.trace_export_{key}", shipped)
        good = type(value) is type(shipped) or (isinstance(shipped, float) and type(value) is int)
        return value if good and setting_problem(f"trace_export_{key}", value) is None else None

    if read("enabled", False) is not True:
        return Config()
    endpoint, rate = read("endpoint", ""), read("sample_rate", 0.1)
    chars = read("max_chars", 500)
    content = read("content", "none")
    # An address or a key name that is not usable is kept apart from none: the status says so.
    key_name = read("key_name", "")
    return Config(
        enabled=True, endpoint=endpoint or "", rate=float(rate) if rate is not None and math.isfinite(rate) else 0.0,
        content=content if content in CONTENT else "none", max_chars=chars if chars is not None else 0,
        environment=read("environment", "") or "", key_name=key_name if key_name is not None else "(not usable)")


def sampled(trace_id: str, rate: float) -> bool:
    """Whether the turn *trace_id* is in the share: the same answer whoever asks, and again."""
    drawn = int.from_bytes(hashlib.sha256(trace_id.encode()).digest()[:8], "big") / 2 ** 64
    return drawn < rate


# ── the words, when the owner asked for them ─────────────────────────────────────


def scrubbed(text: str, limit: int, broker: Any) -> str | None:
    """*text* as it may leave, at most *limit* characters; None when it could not be checked.
    Masked before it is cut: half a key matches no rule."""
    from agents.core.security.log_redaction import REDACTION_UNAVAILABLE, scrub_credentials
    from agents.core.security.scanner import PIIScanner, SecretScanner

    if limit <= 0 or not isinstance(text, str):
        return None
    try:
        out = broker.redact(text) if broker is not None else text
        out = scrub_credentials(out)
        if REDACTION_UNAVAILABLE in out:
            return None
        out = _PHONE.sub("[REDACTED:phone]", PIIScanner().redact(SecretScanner().redact(out)))
    except Exception:  # noqa: BLE001 — fail closed: the words stay here, the numbers go
        logger.warning("a turn's words could not be checked, so its trace goes without them", exc_info=True)
        return None
    return out if len(out) <= limit else out[:limit - 1] + _CUT


# ── OTLP ─────────────────────────────────────────────────────────────────────────


def _attributes(values: Mapping[str, Any]) -> list[dict[str, Any]]:
    def shown(value: Any) -> dict[str, Any]:
        if isinstance(value, bool):
            return {"boolValue": value}
        if isinstance(value, int):
            return {"intValue": str(value)}
        if isinstance(value, float):
            return {"doubleValue": value}
        if isinstance(value, list):
            return {"arrayValue": {"values": [shown(item) for item in value]}}
        return {"stringValue": str(value)}

    return [{"key": key, "value": shown(value)} for key, value in values.items() if value not in ("", None, [])]


def _hex(text: str, digits: int) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:digits]


def trace_id_of(row_id: str) -> str:
    """The OpenTelemetry id: the trace's own id without its dashes, so the two can be compared."""
    bare = row_id.replace("-", "").lower()
    good = len(bare) == 32 and all(letter in "0123456789abcdef" for letter in bare) and bare.strip("0")
    return bare if good else _hex(row_id, 32)


def spans_of(row: Mapping[str, Any], words: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
    """One turn: a span for the whole, one for each step of it, one for each row its bill wrote."""
    trace_id = trace_id_of(row["id"])
    end = int(row["ended"] * 1000)
    start = end - row["ms"]

    def span(name: str, begin: int, finish: int, values: Mapping[str, Any], *, kind: int = 1) -> dict[str, Any]:
        made = {"traceId": trace_id, "spanId": _hex(f"{row['id']}|{len(spans)}", 16), "name": name, "kind": kind,
                "startTimeUnixNano": str(begin * 1_000_000), "endTimeUnixNano": str(finish * 1_000_000),
                "attributes": _attributes(values), "status": {"code": 1 if row["ok"] else 2} if not spans else {}}
        if spans:
            made["parentSpanId"] = spans[0]["spanId"]
        return made

    spans: list[dict[str, Any]] = []
    spans.append(span("nerva.turn", start, end, {
        "nerva.trace.id": row["id"], "nerva.channel": row["channel"], "nerva.route.chosen_by": row["chosen_by"],
        "nerva.agents": row["agents"], "nerva.lookups": row["lookups"], "nerva.only_this_computer": row["held"],
        "gen_ai.usage.input_tokens": row["tokens_in"], "gen_ai.usage.output_tokens": row["tokens_out"],
        "nerva.cost.usd": float(row["cost_usd"]), "nerva.cost.unpriced_calls": row["unpriced_calls"], **(words or {}),
    }))
    at = start
    for name, lasted in row["steps"].items():
        if lasted:
            spans.append(span(f"nerva.{name}", at, at + lasted, {}))
        at += lasted
    for call in row["models"]:
        spans.append(span(f"chat {call['model'] or 'unknown'}", max(start, end - call["ms"]), end, {
            "gen_ai.operation.name": "chat", "gen_ai.provider.name": call["provider"],
            "gen_ai.request.model": call["model"], "gen_ai.agent.name": call["agent"],
            "gen_ai.usage.input_tokens": call["tokens_in"], "gen_ai.usage.output_tokens": call["tokens_out"],
            "nerva.route": call["route"], "nerva.place": call["place"], "nerva.tokens.counted_by": call["counted_by"],
            "nerva.cost.usd": float(call["cost_usd"]), "nerva.cost.priced": call["priced"],
            "nerva.cost.ledger_day": call["ledger_day"],
        }, kind=3))
    return spans


def document(spans: list[dict[str, Any]], environment: str = "") -> dict[str, Any]:
    from agents import __version__

    return {"resourceSpans": [{
        "resource": {"attributes": _attributes({"service.name": "nerva", "service.version": __version__,
                                                "deployment.environment.name": environment})},
        "scopeSpans": [{"scope": {"name": "nerva.traces", "version": "1"}, "spans": spans}]}]}


def lines(rows: Iterable[Mapping[str, Any]]) -> Iterable[str]:
    """The kept turns as OTLP JSON lines, the form a collector's file receiver reads. No words:
    the history holds none."""
    for row in rows:
        try:
            yield json.dumps(document(spans_of(row)), separators=(",", ":")) + "\n"
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):     # a line somebody edited
            logger.warning("a kept trace is not complete and was left out")


# ── sending ──────────────────────────────────────────────────────────────────────


class _NotSent(Exception):
    """Why a request was not taken, in words for the owner; *again* when a second try may help."""

    def __init__(self, why: str, *, again: bool = False):
        super().__init__(why)
        self.again = again


@dataclass(frozen=True)
class _Waiting:
    row: dict[str, Any]
    words: dict[str, str]


class _Client(RequiredEgressHTTPClient):
    def _manifest_mode(self, url: str) -> str:
        """The address the owner typed may be on their network; no other one is ever asked for."""
        return "owner"


def _authorize(orch: Any, asked: str):
    """The kernel's decision for every request; only a grant sends."""
    from agents.core.kernel import Action, Verdict
    from agents.core.kernel.binding import make_action_kernel

    def decide(plugin: str, method: str, url: str, host: str) -> str | None:
        if url != asked:
            return "address_changed"
        kernel = make_action_kernel(orch)
        if kernel is None:
            return "governance_unavailable"
        decision = kernel(Action(kind="plugin.egress", agent=plugin, title=f"trace export {method} {host}", payload={
            "plugin": plugin, "method": method, "host": host, "url": url, "risk_tier": 2}))
        return None if decision.verdict is Verdict.GRANT else decision.reason or "not_granted"

    return decide


class TraceExporter:
    """One per hub, made when the first turn is to be sent."""

    def __init__(self, orch: Any) -> None:
        self._orch = orch
        self._waiting: deque[_Waiting] = deque()
        self._recent: deque[float] = deque()
        self._task: asyncio.Task | None = None
        self._forgets = 0
        self.counts = dict.fromkeys(("sent", "not_in_the_share", "over_the_limit", "kept_here", "dropped"), 0)
        self.last_sent: float | None = None
        self.problem: str | None = None

    def takes(self, row: Mapping[str, Any], found: Config) -> bool:
        """Whether this turn is to be sent; counts why not."""
        if row["held"] and not found.stays_here:
            self.counts["kept_here"] += 1
        elif not sampled(row["id"], found.rate):
            self.counts["not_in_the_share"] += 1
        else:
            now = time.monotonic()
            while self._recent and now - self._recent[0] >= 60:
                self._recent.popleft()
            if len(self._recent) < PER_MINUTE:
                self._recent.append(now)
                return True
            self.counts["over_the_limit"] += 1
        return False

    def put(self, row: dict[str, Any], words: dict[str, str]) -> None:
        self._waiting.append(_Waiting(row, words))
        while len(self._waiting) > QUEUED:
            self._waiting.popleft()
            self.counts["dropped"] += 1
        if self._task is None or self._task.done() or self._task.get_loop() is not asyncio.get_running_loop():
            # A context of its own: what one turn read must not decide about the next one's trace.
            self._task = asyncio.create_task(self._run(), name=PLUGIN, context=contextvars.Context())

    def forget(self) -> None:
        self._forgets += 1              # also what is between two tries
        self._waiting.clear()

    async def _run(self) -> None:
        while self._waiting:
            await asyncio.sleep(GATHER)
            await self._send_waiting()

    async def _send_waiting(self, tries: int = 2) -> None:
        batch = [self._waiting.popleft() for _ in range(min(BATCH, len(self._waiting)))]
        found = config(self._orch)
        if not found.enabled:                   # switched off while they waited
            self.counts["dropped"] += len(batch)
            return
        # The settings of this moment, not of the turn's: a new address or "none" counts at once.
        going = [item for item in batch if found.stays_here or not item.row["held"]]
        self.counts["kept_here"] += len(batch) - len(going)
        if not going:
            return
        forgets = self._forgets
        try:
            spans = [span for item in going for span in spans_of(item.row, item.words if found.content == "text" else None)]
            for left in range(tries - 1, -1, -1):
                try:
                    await self._post(found, spans)
                    break
                except _NotSent as exc:
                    if not (exc.again and left):
                        raise
                await asyncio.sleep(AGAIN)
                if self._forgets != forgets:
                    self.counts["dropped"] += len(going)
                    return
        except asyncio.CancelledError:          # the hub stops: `aclose` tries these once more
            if self._forgets == forgets:
                self._waiting.extendleft(reversed(going))
            raise
        except Exception as exc:  # noqa: BLE001 — a trace that cannot be sent must not end the sending
            why = str(exc) if isinstance(exc, _NotSent) else f"they could not be prepared ({type(exc).__name__})"
            self.counts["dropped"] += len(going)
            if self.problem != why:
                logger.warning("traces were not sent: %s", why)
            self.problem = why
        else:
            self.counts["sent"] += len(going)
            self.last_sent, self.problem = time.time(), None

    async def _headers(self, found: Config) -> dict[str, str]:
        if not found.key_name:
            return {}
        from agents.core.security.secret_broker import SecretBroker

        broker = getattr(self._orch, "secret_broker", None)
        value = ""
        if broker is not None:
            out = await asyncio.to_thread(broker.inject, SecretBroker.reference(found.key_name), approved=True, background=True)
            value = str(out.get("text") or "").strip() if out.get("injected") == [found.key_name] else ""
        if not value or not value.isascii() or not value.isprintable():
            raise _NotSent("nothing usable is stored under the name in trace_export_key_name")
        return {"Authorization": value if " " in value else f"Bearer {value}"}

    async def _post(self, found: Config, spans: list[dict[str, Any]]) -> None:
        if not found.endpoint:
            raise _NotSent("no usable address in trace_export_endpoint")
        body = await asyncio.to_thread(lambda: json.dumps(document(spans, found.environment), separators=(",", ":")).encode())
        headers = {"Content-Type": "application/json", **await self._headers(found)}
        client = _Client(PLUGIN, timeouts=PluginTimeouts(connect=5.0, read=5.0, total=5.0),
                         authorize_egress=_authorize(self._orch, found.url))
        try:
            async with (asyncio.timeout(WHOLE), client,
                        client.stream("POST", found.url, content=body, headers=headers, follow_redirects=False) as answer):
                status, said = answer.status_code, bytearray()
                async for chunk in answer.aiter_bytes():
                    said += chunk
                    if len(said) > MAX_ANSWER:
                        break
        except PluginEgressError as exc:
            raise _NotSent(f"not allowed ({exc})") from None
        except Exception as exc:  # noqa: BLE001 — a collector that is away is no fault of the hub
            raise _NotSent(f"the collector did not answer ({type(exc).__name__})", again=True) from None
        if not 200 <= status < 300:
            raise _NotSent(f"the collector answered HTTP {status}", again=status == 429 or status >= 500)
        if refused := _refused(bytes(said)):
            raise _NotSent(f"the collector refused {refused} spans")

    async def aclose(self) -> None:
        """The hub's stop: what waits is sent once, within :data:`CLOSING` seconds."""
        task, self._task = self._task, None
        if task is not None and not task.done() and task.get_loop() is asyncio.get_running_loop():
            task.cancel()
            await asyncio.wait({task}, timeout=CLOSING)

        async def rest() -> None:
            while self._waiting:
                await self._send_waiting(tries=1)

        if self._waiting:
            last = asyncio.create_task(rest(), context=contextvars.Context())
            _done, late = await asyncio.wait({last}, timeout=CLOSING)
            for one in late:
                one.cancel()
            self.counts["dropped"] += len(self._waiting)
            self._waiting.clear()

    def waiting(self) -> int:
        return len(self._waiting)


def _refused(said: bytes) -> int:
    """How many spans a collector that answered 200 says it did not take."""
    try:
        return max(0, int(json.loads(said)["partialSuccess"]["rejectedSpans"]))
    except (ValueError, KeyError, TypeError, RecursionError):
        return 0


# ── the hub's side ───────────────────────────────────────────────────────────────


def exporter_of(orch: Any) -> TraceExporter:
    return orch.__dict__.setdefault("_trace_exporter", TraceExporter(orch))


async def after_turn(orch: Any, trace: Mapping[str, Any] | None, calls: Iterable[Mapping[str, Any]], *, question: str,
                     answer: str | None, contributors: Iterable[str] | None, **turn: Any) -> None:
    """What a finished turn leaves: one line in the history, and, when the owner exports, one
    trace that waits for the collector. *trace* is the tracer's; None leaves nothing. *answer* is None
    when an error stands in it."""
    from agents.core.memory.local_hold import open_contributors

    if not trace or not trace.get("id"):
        return
    row = row_of(trace, calls, held=not open_contributors(contributors), **turn)
    if not await asyncio.to_thread(TRACE_HISTORY.add, row):
        return
    found = config(orch)
    if not found.enabled:
        return
    exporter = exporter_of(orch)
    if not exporter.takes(row, found):
        return
    words = {}
    if found.content == "text" and not row["held"]:
        broker = getattr(orch, "secret_broker", None)
        for name, text in (("nerva.question", question), ("nerva.answer", answer)):
            said = await asyncio.to_thread(scrubbed, text, found.max_chars, broker)
            if said is not None:
                words[name] = said
    exporter.put(row, words)


def forget(orch: Any) -> None:
    """Traces that wait for the collector are dropped (the owner cleared them, or forgets everything)."""
    exporter = getattr(orch, "__dict__", {}).get("_trace_exporter")
    if exporter is not None:
        exporter.forget()


async def aclose(orch: Any) -> None:
    exporter = getattr(orch, "__dict__", {}).get("_trace_exporter")
    if exporter is not None:
        await exporter.aclose()


def status(orch: Any) -> dict[str, Any]:
    """What the owner is told: whether it is on, where to, what was sent and why not."""
    found = config(orch)
    exporter = getattr(orch, "__dict__", {}).get("_trace_exporter")
    counts = dict(exporter.counts) if exporter is not None else dict.fromkeys(
        ("sent", "not_in_the_share", "over_the_limit", "kept_here", "dropped"), 0)
    problem = exporter.problem if exporter is not None else None
    if found.enabled and not found.endpoint:
        problem = "It is on without a usable address: set observability.trace_export_endpoint"
    return {"enabled": found.enabled, "to": found.host if found.enabled else "", "content": found.content, "rate": found.rate,
            "waiting": exporter.waiting() if exporter is not None else 0, **counts,
            "last_sent": exporter.last_sent if exporter is not None else None, "problem": problem if found.enabled else None}


__all__ = ["CATEGORY", "after_turn", "aclose", "config", "exporter_of", "forget", "lines", "setting_problem", "status"]
