"""H370: every request to a cloud model, counted before it is sent and priced by what came back.

``cost_tracker`` keeps one row per agent and model of a finished turn. That is what a page about
agents needs, and too late for a limit: two turns that start together both see the same total, and
a call that was cancelled, or made outside a turn, never gets a row. Here the unit is the request.

- **Set aside.** ``egress._recorder`` runs before every model request and calls :func:`admit`. It
  works out the most the request can cost, and under a daily limit refuses it when that no longer
  fits. Otherwise the amount is set aside in the same transaction, so of two requests that would
  only fit alone one is refused, in this process or in another one.
- **Settled.** The adapter hands the provider's own token counts to :func:`settle`, and the amount
  set aside becomes what they come to; OpenRouter reports the charge itself, which is taken as is.
- **Never forgotten.** A request that was cancelled, cut off or whose counts nobody read keeps its
  whole amount, and is shown as not confirmed. One that never left, or that the provider refused,
  costs nothing.

- **Whose, and what for.** Each row names the conversation (its id), the agent and the purpose of
  the request (H385), so that "what used this account?" has an answer. Deleting a conversation
  empties its id here (:func:`forget_session`).

The file holds providers, models, counts, amounts and those three names; no text of a request.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import sqlite3
import threading
import time
import uuid
import weakref
from contextlib import closing
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from agents.core.persistence.shared_file import one_writer, use_wal

logger = logging.getLogger("jarvis.llm.cloud_ledger")

KEPT_DAYS = 400                      #: as the cost meter
BUSY_SECONDS = 2.0
#: How a request is turned into the most tokens it can have. Text is about four bytes a token in
#: English and about two in the densest text a prompt holds; an image is a fixed number of tokens.
DENSE_BYTES, USUAL_BYTES = 2, 4
IMAGE_TOKENS = 5_000
MEDIA_BYTES = 20                     #: of a video, a recording or a document sent inside the request
REMOTE_MEDIA_TOKENS = 1_000_000      #: of one the provider fetches itself
CACHED_CONTEXT_TOKENS = 200_000      #: behind a Gemini cache name, paid at the cached rate
UNSTATED_OUTPUT = 32_768             #: a request that names no limit, to a model whose own is unknown
#: A gateway that gave up waiting says nothing about whether the model answered and was billed.
_MAYBE_BILLED = frozenset({504, 524})

_LOCAL = frozenset({"ollama", "lm-studio"})

OPEN, SETTLED, REFUSED = "open", "settled", "refused"


class LedgerUnavailable(RuntimeError):
    """The file cannot be read or written, so a limit cannot be kept."""


class UnknownRequest(LookupError):
    """A page of an account's requests was asked for from a request that is not in its record."""


class OverLimit(Exception):
    """The request does not fit. ``str()`` is the sentence for the owner."""


class OverTurnLimit(OverLimit):
    """H286: it does not fit in what this one answer may spend."""


@dataclass(eq=False)
class _Request:
    """One request on its way: what :func:`settle` needs once its answer is read."""

    provider: str
    model: str
    kind: str
    price: dict | None                       # declared by the owner of a named endpoint
    bound_usd: float | None
    path: Path
    day: str
    task: str = ""
    charges: bool = False                    # OpenRouter answers with what it charged
    session: str = ""
    agent: str = ""
    purpose: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    left: bool = False                       # bytes of it were handed to the network
    held: bool = True                        # it has a row
    final_usd: float | None = None           # H608: what it came to, once that is known

    @property
    def counted_usd(self) -> float:
        """What it counts for now: its cost, or the most it can be until that is known."""
        return (self.bound_usd or 0.0) if self.final_usd is None else self.final_usd


#: The request each task (or thread) sent last: an adapter reads its answer where it sent it.
_current: dict[object, _Request] = {}
_by_request: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_prices: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_lock = threading.RLock()
_ready: set[Path] = set()
_path_override: Path | None = None
#: ``(weak router, a guest pays)`` of the route the running call was authorized on.
_ROUTE: ContextVar[tuple | None] = ContextVar("cloud_ledger_route", default=None)


def set_path(path: str | Path | None) -> None:
    """Another file, or None for the one beside the cost meter."""
    global _path_override
    _path_override = None if path is None else Path(path)


def _path() -> Path:
    from agents.core import cost_tracker

    return _path_override or cost_tracker._store_path().with_name("cloud_requests.db")


def note_route(router, *, guest_pays: bool) -> None:
    """``data_handling.authorize`` allowed a cloud route; the request that follows belongs to it."""
    try:
        held = weakref.ref(router)
    except TypeError:                        # None, or a stand-in that cannot be weakly held
        held = None
    _ROUTE.set((held, guest_pays))


def declare_price(request, price: dict | None) -> None:
    """What the owner said a named endpoint costs (USD per million tokens), or None: not said."""
    _prices[request] = price


# ── the file ──────────────────────────────────────────────────────────────────────

def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=BUSY_SECONDS, isolation_level=None)
    try:
        use_wal(conn, BUSY_SECONDS)
        conn.execute("PRAGMA synchronous=NORMAL")
        if path not in _ready:
            with one_writer(conn):
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='requests'").fetchone():
                    _create(conn)
                have = {row[1] for row in conn.execute("PRAGMA table_info(requests)")}
                for name in ("session", "agent", "purpose"):         # H385: rows from before stay unnamed
                    if name not in have:
                        conn.execute(f"ALTER TABLE requests ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
            _ready.add(path)
    except BaseException:
        conn.close()
        raise
    return conn


def _create(conn) -> None:
    conn.execute("CREATE TABLE requests (id TEXT PRIMARY KEY, day TEXT NOT NULL, at REAL NOT NULL,"
                 " provider TEXT NOT NULL, model TEXT NOT NULL, kind TEXT NOT NULL, task TEXT NOT NULL,"
                 " state TEXT NOT NULL, input_tokens INTEGER NOT NULL DEFAULT 0,"
                 " output_tokens INTEGER NOT NULL DEFAULT 0, cache_read_tokens INTEGER NOT NULL DEFAULT 0,"
                 " cache_write_tokens INTEGER NOT NULL DEFAULT 0, cost_usd REAL, bound_usd REAL,"
                 " basis TEXT NOT NULL DEFAULT '')")
    conn.execute("CREATE INDEX requests_day ON requests (day)")
    conn.execute("CREATE TABLE days (day TEXT PRIMARY KEY, before TEXT NOT NULL DEFAULT '', short_usd REAL)")
    # What the cost meter already had when this file was made: those requests have no row here.
    from agents.core import cost_tracker

    report = cost_tracker.limit_report()         # H426: with the bills still on their way into it
    before = {json.dumps([row["route"], row["model"], row["locality"]]): [row["cost_usd"], row["unpriced_calls"], row["calls"]]
              for row in report.get("rows", ()) if row["locality"] != "local"}
    conn.execute("INSERT INTO days (day, before) VALUES (?, ?)", (cost_tracker._today(), json.dumps(before)))


def _open_file(*, make: bool = True) -> sqlite3.Connection | None:
    """The file, or None when there is none yet and none is asked for."""
    from agents.core.cost_tracker import CostMeterUnavailable

    path = _path()
    try:
        if not path.exists():
            _ready.discard(path)
            if not make:
                return None
            path.parent.mkdir(parents=True, exist_ok=True)
        return _connect(path)
    except (OSError, sqlite3.Error, CostMeterUnavailable) as exc:
        raise LedgerUnavailable(type(exc).__name__) from exc


# ── what a request can cost ───────────────────────────────────────────────────────

def _payload(request) -> tuple[dict, int]:
    try:
        content = request.content
        payload = json.loads(content)
    except (AttributeError, RuntimeError, ValueError):
        return {}, 0
    return (payload if isinstance(payload, dict) else {}), len(content)


def _media(value: Any) -> tuple[int, int]:
    """``(characters of the request that are media, the tokens they can be)``."""
    size = tokens = 0
    stack: list[Any] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            kind = str(item.get("mimeType") or item.get("mime_type") or item.get("media_type") or "").lower()
            data = item.get("data")
            if kind and isinstance(data, str):
                size += len(data)
                tokens += IMAGE_TOKENS if kind.startswith("image/") else len(data) // MEDIA_BYTES
            elif item.get("fileUri") or item.get("file_uri") or item.get("type") in ("video_url", "input_video"):
                inline = item.get("video_url")
                inline = inline.get("url") if isinstance(inline, dict) else inline
                if isinstance(inline, str) and inline.startswith("data:"):
                    size += len(inline)
                    tokens += len(inline) // MEDIA_BYTES
                else:
                    tokens += REMOTE_MEDIA_TOKENS
            elif item.get("type") in ("image_url", "input_image", "image"):
                tokens += IMAGE_TOKENS
                size += sum(len(text) for text in _texts(item) if text.startswith("data:") or len(text) > 4096)
            else:
                stack.extend(item.values())
    return size, tokens


def _texts(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


def _most_output(payload: dict, provider: str, model: str) -> int:
    from . import model_catalog

    places = [payload.get(name) for name in ("max_tokens", "max_completion_tokens", "max_output_tokens")]
    for holder, name in (("generationConfig", "maxOutputTokens"), ("options", "num_predict")):
        held = payload.get(holder)
        places.append(held.get(name) if isinstance(held, dict) else None)
    stated = [value for value in places if type(value) is int and value > 0]
    if stated:
        most = max(stated)
    else:
        listed = model_catalog.row(provider, model)
        most = listed.output if listed is not None and listed.output else UNSTATED_OUTPUT
    config = payload.get("generationConfig")
    answers = payload.get("n") or (config.get("candidateCount") if isinstance(config, dict) else None)
    return most * (answers if type(answers) is int and answers > 1 else 1)


def _price(provider: str, model: str, declared: dict | None, size: int) -> dict | None:
    from agents.core.cost_tracker import _price_for

    if provider.startswith("custom:"):
        return declared
    if provider == "openrouter" and model.endswith(":free"):
        return {"input": 0.0, "output": 0.0, "cached": 0.0, "cache_write": 0.0}
    return _price_for(model, "cloud", provider, size)


def price_of(provider: str, model: str, prompt_tokens: int = 0) -> dict | None:
    """The price that a request to *model* of a built-in *provider* will be held to, or None."""
    return _price(provider, model, None, prompt_tokens)


def guest_pays() -> bool:
    """Whether the running call was authorized on a guest's own key: not the owner's money."""
    governed = _ROUTE.get()
    return governed is not None and bool(governed[1])


def _bound(request, payload: dict, size: int, provider: str, model: str, kind: str,
           declared: dict | None) -> float | None:
    """The most this request can cost, or None when nobody recorded a price."""
    from .chatgpt_plan import _PROVIDER as PLAN

    if provider == PLAN:                     # an account with a monthly price; no request has one
        return 0.0
    chars, media = _media(payload)
    text = max(0, size - chars)
    most_in, usual_in = text // DENSE_BYTES + media, text // USUAL_BYTES + media
    amounts = []
    names = payload.get("models")            # OpenRouter may answer with any model of this list
    for name in {model, *(row for row in names if isinstance(row, str))} if isinstance(names, list) else {model}:
        price = _price(provider, name, declared, usual_in)
        if price is None:
            return None
        amount = most_in * max(price["input"], price.get("cache_write") or 0.0)
        if kind != "cache":
            amount += _most_output(payload, provider, name) * price["output"]
        if payload.get("cachedContent"):
            rate = price.get("cached")
            amount += CACHED_CONTEXT_TOKENS * (price["input"] if rate is None else rate)
        amounts.append(amount / 1_000_000)
    return max(amounts)


def _kind(request) -> str:
    """``generation``, ``cache`` (Gemini is paid to read what it will keep), or "": not billed by token."""
    from agents.core.turn_usage import _generation_request

    if _generation_request(request):
        return "generation"
    return "cache" if request.method.upper() == "POST" and request.url.path.endswith("/cachedContents") else ""


# ── what today came to ────────────────────────────────────────────────────────────

def _requests_of(row_model: str, sent: dict[tuple[str, str], int]) -> int:
    """How many requests here went to the model a row of the cost meter names."""
    return sum(count for (provider, model), count in sent.items() if row_model in (model, f"{provider}/{model}"))


def _standing(conn, report: dict, today: str, open_turn_usd: float) -> dict:
    """What counts toward today's limit. *report* is the cost meter's day. A row of it counts up to
    what it was when this file began, and whole when it has more calls than the requests counted
    here: another kind of client, or a proxy on this computer, sent those."""
    sent: dict[tuple[str, str], int] = {}
    confirmed, set_aside, waiting, unpriced, short, before = 0.0, 0.0, 0, 0, None, {}
    if conn is not None:
        for provider, model, state, count, cost, bound, blank in conn.execute(
                "SELECT provider, model, state, COUNT(*), SUM(cost_usd), SUM(bound_usd),"
                " SUM(CASE WHEN state='settled' THEN cost_usd IS NULL ELSE bound_usd IS NULL END)"
                " FROM requests WHERE day=? GROUP BY provider, model, state", (today,)):
            if state == REFUSED:
                continue
            sent[provider, model] = sent.get((provider, model), 0) + count
            unpriced += blank or 0
            if state == SETTLED:
                confirmed += cost or 0.0
            else:
                set_aside += bound or 0.0
                waiting += count
        held = conn.execute("SELECT before, short_usd FROM days WHERE day=?", (today,)).fetchone()
        if held is not None:
            before, short = json.loads(held[0] or "{}"), held[1]
    detailed = 0.0
    for row in report.get("rows", ()):
        detailed += row["cost_usd"]
        cost, blank = row["cost_usd"], row["unpriced_calls"]
        older = before.get(json.dumps([row["route"], row["model"], row["locality"]]), (0.0, 0, 0))
        if 0 < _requests_of(row["model"], sent) >= row["calls"] - older[2]:
            cost, blank = older[:2]
        confirmed += cost
        unpriced += blank
    if "rows" not in report:
        unpriced += report["today_unpriced_calls"]
    confirmed += max(0.0, report["today_usd"] - detailed)      # older dollars without a row
    if not sent:
        confirmed += open_turn_usd                             # a client that is not counted here
    counted = confirmed + set_aside
    if not math.isfinite(counted) or counted < 0:
        raise LedgerUnavailable("amount")
    return {"counted_usd": counted, "confirmed_usd": confirmed, "set_aside_usd": set_aside,
            "unconfirmed_requests": waiting, "unpriced": unpriced, "short_usd": short}


def _meter() -> tuple[dict, str, float]:
    from agents.core import cost_tracker
    from agents.core.turn_usage import current_turn_usage

    turn = current_turn_usage()
    # H426: bills still being written count too, and a cost record in use is not waited for.
    return cost_tracker.limit_report(), cost_tracker._today(), 0.0 if turn is None else turn.known_cost_usd()


def standing() -> dict:
    """What counts toward the limit now, from every process on this data folder."""
    report, today, open_turn = _meter()
    conn = _open_file(make=False)
    try:
        with closing(conn) if conn is not None else _nothing():
            return _standing(conn, report, today, open_turn)
    except (sqlite3.Error, ValueError) as exc:
        raise LedgerUnavailable(type(exc).__name__) from exc


class _nothing:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return None


# ── before a request leaves ───────────────────────────────────────────────────────

def _owner() -> object:
    from agents.core.turn_usage import _owner as owner

    return owner()


def in_flight() -> bool:
    """Whether the running task has a request that was let through and is about to leave: a
    second look at the limit, inside the transport, must not count that request against itself."""
    with _lock:
        held = _current.get(_owner())
    return held is not None and held.held and not held.left


def _forget(owner: object) -> None:
    """The task sends another request, or ended. An answer it did not count is counted no more: the
    request keeps its whole amount."""
    with _lock:
        _current.pop(owner, None)


def dollars(amount: float) -> str:
    return f"${amount:,.4f}" if amount < 1 else f"${amount:,.2f}"


UNPRICED_TODAY = ("A call today has no known price. The daily cloud limit holds further cloud requests "
                  "until the next UTC day.")
REACHED = "The daily cloud limit was reached. Check Provider Quota or wait for the next UTC day."


def does_not_fit(now: dict, cap: float, needed: float) -> str:
    """Why a request of at most *needed* dollars may not go, or ""."""
    if now["unpriced"]:
        return UNPRICED_TODAY
    counted = now["counted_usd"]
    if counted >= cap:
        if now["set_aside_usd"] and now["confirmed_usd"] < cap:
            return (f"The daily cloud limit of {dollars(cap)} is taken: {dollars(now['confirmed_usd'])} was spent and "
                    f"{dollars(now['set_aside_usd'])} is set aside for requests that are running or whose cost is not "
                    "confirmed. Try again when they end, or check Provider Quota.")
        return REACHED
    if counted + needed <= cap:
        return ""
    if now["confirmed_usd"] + needed <= cap:
        return (f"This request could cost up to {dollars(needed)}, and the daily cloud limit has {dollars(cap - counted)} "
                f"free while {dollars(now['set_aside_usd'])} is set aside for requests that are running or whose cost is "
                "not confirmed. Try again when they end, or check Provider Quota.")
    return (f"This request could cost up to {dollars(needed)}, and {dollars(cap - counted)} of the daily cloud limit is "
            "left. Raise the limit in Settings, use a local model, or wait for the next UTC day.")


def _admit(request, backend: str, route: str) -> _Request | None:
    """Set the request's amount aside, or raise :class:`OverLimit`. Runs off the event loop."""
    from agents.core.http_client import host_is_local

    from . import cloud_spend, turn_cost
    from .provider_routing import at_openrouter

    kind = _kind(request)
    if not kind or backend in _LOCAL:
        return None
    governed = _ROUTE.get()
    if governed is not None and governed[1]:     # a guest's own key: not the owner's money
        return None
    declared = _prices.get(request)
    payload, size = _payload(request)
    from .quota import request_model

    model = (request_model(request) or str(payload.get("model") or "")).removeprefix("models/")[:256] or "unknown"
    host = (request.url.host or "").lower().rstrip(".")
    charges = at_openrouter(str(request.url))
    if charges and not backend.startswith("custom:"):
        backend = "openrouter"               # the judge and the image model reach it under other names
    at_home = host_is_local(host)
    if at_home and not route.startswith(("cloud", "claude", "gemini")):
        return None
    try:
        bound = _bound(request, payload, size, backend, model, kind, declared)
    except Exception:  # noqa: BLE001 — a request nobody can price is one without a price
        logger.warning("a request could not be priced before it was sent", exc_info=True)
        bound = None
    if at_home and bound is None:                # the cost meter counts it after the turn, as before
        return None
    router = governed[0]() if governed is not None and governed[0] is not None else None
    cap = cloud_spend.saved_cap() if router is None else cloud_spend.effective_cap(router)
    if cap is None:
        raise OverLimit(cloud_spend.UNREADABLE_LIMIT)
    if cap and bound is None:
        raise OverLimit(f"{model} has no known price, so the daily cloud limit cannot be kept with it. Choose a model "
                        "with a known price, or turn the limit off in Settings.")
    request_id = uuid.uuid4().hex
    if why := turn_cost.hold(request_id, bound, cloud_spend.turn_cap(), model):
        raise OverTurnLimit(why)
    try:
        row = _set_aside(request_id, backend, model, kind, declared, bound, cap, charges)
    except BaseException:
        turn_cost.settle(request_id, 0.0)            # it does not leave
        raise
    return row


def _set_aside(request_id: str, backend: str, model: str, kind: str, declared: dict | None, bound: float | None,
               cap: float, charges: bool) -> _Request | None:
    """The row of a request that may go, or :class:`OverLimit` when the day has no room for it."""
    from . import cloud_spend
    from .data_handling import current_auxiliary_task

    path = _path()
    try:
        meter = _meter() if cap else None
        from agents.core import cost_tracker

        today = cost_tracker._today()
        row = _Request(backend, model, kind, declared, bound, path, today, current_auxiliary_task() or "", charges,
                       *_made_for(backend), id=request_id)
        with closing(_open_file()) as conn, one_writer(conn):
            if cap:
                now = _standing(conn, *meter)
                if reason := does_not_fit(now, cap, bound):
                    if bound and not now["unpriced"]:
                        _remember_short(conn, today, bound)
                    refused = OverLimit(reason)
                else:
                    refused = None
            else:
                refused = None
            if refused is None:
                _insert(conn, row)
                conn.execute("DELETE FROM requests WHERE day < ?", (_oldest(today),))
                conn.execute("DELETE FROM days WHERE day < ?", (_oldest(today),))
        if refused is not None:
            raise refused
        return row
    except OverLimit:
        raise
    except Exception as exc:
        if cap:
            raise OverLimit(cloud_spend.UNREADABLE_SPEND) from exc
        logger.warning("a cloud request was not counted (type=%s)", type(exc).__name__)
        return None


def _made_for(backend: str) -> tuple[str, str, str]:
    """``(conversation, agent, purpose)`` of the request the running code is about to send."""
    from agents.core import session_runtime
    from agents.core.turn_usage import who_asks

    from .data_handling import current_auxiliary_task
    from .request_context import current_session

    turn = session_runtime.current()
    session = current_session() or (turn.session if turn is not None else "")
    agent, own = who_asks()
    where = session_runtime.surface()
    if purpose := current_auxiliary_task():
        pass
    elif backend == "nous":                      # the picture route of that account
        purpose = "pictures"
    elif not own:
        purpose = "joining answers"
    elif where not in ("", "web", "telegram", "voice"):       # a job, a sub-agent, a room, a workflow, …
        purpose = where
    else:
        purpose = "hub-started turn" if session_runtime.turn_is_the_hubs_own() else "chat"
    return str(session)[:256], agent, purpose[:64]


def _oldest(today: str) -> str:
    return (date.fromisoformat(today) - timedelta(days=KEPT_DAYS)).isoformat()


def _remember_short(conn, today: str, needed: float) -> None:
    """The smallest request that did not fit: routing asks no cloud model while less than that is free."""
    conn.execute("INSERT INTO days (day, short_usd) VALUES (?, ?) ON CONFLICT(day) DO UPDATE SET"
                 " short_usd=MIN(COALESCE(short_usd, excluded.short_usd), excluded.short_usd)", (today, needed))


def _insert(conn, row: _Request) -> None:
    conn.execute("INSERT OR REPLACE INTO requests (id, day, at, provider, model, kind, task, state, bound_usd,"
                 " session, agent, purpose) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (row.id, row.day, time.time(), row.provider, row.model, row.kind, row.task, OPEN, row.bound_usd,
                  row.session, row.agent, row.purpose))


def is_billable(request) -> bool:
    """Whether a request of this kind is one that a provider bills by the token."""
    return bool(_kind(request))


def row_of(request) -> _Request | None:
    """The row :func:`admit` made for *request*; None when it made none."""
    with _lock:
        return _by_request.get(request)


def costs_nothing(request, backend: str) -> bool:
    """H608: whether a request without a row is one to a model on this computer or in this
    network. Any other request without a row could not be counted."""
    from agents.core.http_client import host_is_local

    if backend in _LOCAL:
        return True
    host = (request.url.host or "").lower().rstrip(".")
    return host_is_local(host) and not _route_now().startswith(("cloud", "claude", "gemini"))


def _begin(request, row: _Request | None, *, trace: bool) -> None:
    owner = _owner()
    if row is None:
        return
    with _lock:
        _current[owner] = row
        _by_request[request] = row
    if isinstance(owner, asyncio.Task):
        owner.add_done_callback(_forget)
    if trace:
        follow(request, request)


def _route_now() -> str:
    from agents.core.turn_usage import current_route

    return current_route()


async def admit(request, backend: str, *, trace: bool = True) -> None:
    """Called for every model request before its transport. *trace* off: the transport refuses a
    request with a field it does not know, and follows the one it really sends (:func:`follow`)."""
    if not _kind(request):
        return
    _forget(_owner())
    if backend in _LOCAL:
        return
    work = asyncio.ensure_future(asyncio.to_thread(_admit, request, backend, _route_now()))
    try:
        row = await asyncio.shield(work)
    except asyncio.CancelledError:
        work.add_done_callback(_undo)
        raise
    _begin(request, row, trace=trace)


def _undo(work: asyncio.Future) -> None:
    """The caller was cancelled while its request was being counted: it never left."""
    if not work.cancelled() and work.exception() is None and work.result() is not None:
        _release(work.result())


def admit_sync(request, backend: str) -> None:
    if _kind(request):
        _forget(_owner())
        _begin(request, _admit(request, backend, _route_now()), trace=False)
        with _lock:
            if (row := _by_request.get(request)) is not None:
                row.left = True


def follow(request, wire) -> None:
    """Watch the connection of *wire*, the request really sent for *request*: one whose bytes were
    never handed over (no network, a refused connection) costs nothing."""
    with _lock:
        row = _by_request.get(request)
    if row is None or "trace" in wire.extensions:
        return

    from . import turn_cost

    async def seen(event: str, info: dict) -> None:
        sent = info.get("request")
        method = getattr(sent, "method", b"")
        if event.endswith("send_request_headers.started") and method not in (b"CONNECT", "CONNECT"):
            row.left = True
            if not row.held:                 # a second connection after a failed one
                await asyncio.to_thread(_write, row, _insert)
                row.held = True
                turn_cost.settle(row.id, row.bound_usd)
        elif event.startswith("connection.") and event.endswith(".failed") and not row.left:
            _release(row)

    wire.extensions["trace"] = seen


def answered(response) -> None:
    """The provider's status line is here. A refused request is not billed."""
    with _lock:
        row = _by_request.get(response.request)
    if row is None:
        return
    row.left = True
    if response.status_code >= 300 and response.status_code not in _MAYBE_BILLED:
        _finish(row, REFUSED, cost=0.0, basis="refused")


def never_sent(request) -> None:
    """The transport refused the request itself."""
    with _lock:
        row = _by_request.get(request)
    if row is not None and not row.left:
        _release(row)


# ── after its answer ──────────────────────────────────────────────────────────────

def _write(row: _Request, change) -> bool:
    try:
        with closing(_connect(row.path)) as conn, one_writer(conn):
            change(conn, row)
        return True
    except (OSError, sqlite3.Error) as exc:
        # The row keeps its whole amount, so the limit errs on the safe side.
        logger.warning("a cloud request's cost was not updated (type=%s)", type(exc).__name__)
        return False


def _drop(row: _Request) -> None:
    with _lock:
        for owner in [owner for owner, held in _current.items() if held is row]:
            _current.pop(owner, None)


def _release(row: _Request) -> None:
    from . import turn_cost

    if row.held and _write(row, lambda conn, _row: conn.execute("DELETE FROM requests WHERE id=?", (row.id,))):
        row.held = False
        row.final_usd = 0.0
        turn_cost.settle(row.id, 0.0)


def _finish(row: _Request, state: str, *, cost: float | None, basis: str, counts=(0, 0, 0, 0)) -> None:
    from . import turn_cost

    _drop(row)
    if cost is not None:
        row.final_usd = cost
    turn_cost.settle(row.id, cost)
    _write(row, lambda conn, _row: conn.execute(
        "UPDATE requests SET state=?, cost_usd=?, basis=?, input_tokens=?, output_tokens=?, cache_read_tokens=?,"
        " cache_write_tokens=? WHERE id=? AND state='open'", (state, cost, basis, *counts, row.id)))


def _charged(answer: Any) -> float | None:
    """OpenRouter's own charge for this answer. With the owner's key of the vendor behind it
    (``is_byok``), the vendor bills its part itself."""
    usage = answer.get("usage") if isinstance(answer, dict) else None
    if not isinstance(usage, dict):
        return None

    def amount(value):
        return float(value) if type(value) in (int, float) and math.isfinite(value) and 0 <= value < 1e6 else None

    charge = amount(usage.get("cost"))
    if charge is not None and usage.get("is_byok") is True:
        details = usage.get("cost_details")
        vendor = amount(details.get("upstream_inference_cost")) if isinstance(details, dict) else None
        return None if vendor is None else charge + vendor
    return charge


def settle(usage: Any, answer: Any = None) -> None:
    """The provider's counts for the last request of this task; *answer* is the body they came in,
    where it can hold the charge itself. Counts that are not there leave the whole amount set aside."""
    with _lock:
        row = _current.get(_owner())
    if row is None or not row.held:
        return
    try:
        _settle(row, usage, answer)
    except Exception as exc:  # noqa: BLE001 — counting never costs the person the answer
        logger.warning("a cloud request's cost was not settled (type=%s)", type(exc).__name__)


def refused_midway() -> None:
    """The provider opened the answer only to say that it would not give one."""
    with _lock:
        row = _current.get(_owner())
    if row is not None and row.held:
        _finish(row, REFUSED, cost=0.0, basis="refused")


def _settle(row: _Request, usage: Any, answer: Any) -> None:
    from agents.core.cost_tracker import _cost_of

    from .chatgpt_plan import _PROVIDER as PLAN

    fresh, output, read, wrote = (getattr(usage, name, 0) for name in
                                  ("input_tokens", "output_tokens", "cache_read", "cache_write"))
    if any(type(count) is not int or count < 0 for count in (fresh, output, read, wrote)):
        return
    prompt = fresh + read + wrote
    # A provider leaves out a counter that is zero, so the two that matter are enough.
    if getattr(usage, "counts_complete", None) is False and not (prompt and (output or row.kind == "cache")):
        return
    if not read:                             # an inclusive count: its cached part, where it was named
        seen = getattr(usage, "observed_cache_read", None)
        read = seen if type(seen) is int and 0 < seen <= prompt - wrote else 0
    counts = (prompt, output, read, wrote)
    charge = _charged(answer) if row.charges else None
    if row.provider == PLAN:
        cost, basis = 0.0, "plan"
    elif charge is not None:
        cost, basis = charge, "charged"
    else:
        cost, known = _cost_of(lambda size: _price(row.provider, row.model, row.price, size), prompt, output, (counts,))
        basis = "owner_price" if row.provider.startswith("custom:") else "list_price"
        if not known:
            cost, basis = None, "no_price"
    _finish(row, SETTLED, cost=cost, basis=basis, counts=counts)


# ── what the page and the terminal show ───────────────────────────────────────────

_SUMS = ("requests", "confirmed_requests", "refused_requests", "unconfirmed_requests", "unpriced_requests",
         "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cost_usd", "unconfirmed_usd",
         "charged_requests")


def day_report(day: str, last: str | None = None) -> dict:
    """The requests of one UTC day by provider and model, as the providers counted them;
    with *last*, of the days from *day* to *last* together (H143)."""
    rows = []
    conn = _open_file(make=False)
    if conn is not None:
        try:
            with closing(conn):
                found = conn.execute(
                    "SELECT provider, model, SUM(state<>'refused'), SUM(state='settled'), SUM(state='refused'),"
                    " SUM(state='open'), SUM(CASE state WHEN 'settled' THEN cost_usd IS NULL WHEN 'open' THEN"
                    " bound_usd IS NULL ELSE 0 END), SUM(input_tokens), SUM(output_tokens), SUM(cache_read_tokens),"
                    " SUM(cache_write_tokens), COALESCE(SUM(CASE WHEN state='settled' THEN cost_usd END), 0.0),"
                    " COALESCE(SUM(CASE WHEN state='open' THEN bound_usd END), 0.0), SUM(basis='charged')"
                    " FROM requests WHERE day BETWEEN ? AND ? GROUP BY provider, model ORDER BY provider, model",
                    (day, last or day)).fetchall()
        except sqlite3.Error as exc:
            raise LedgerUnavailable(type(exc).__name__) from exc
        rows = [{"provider": row[0], "model": row[1], **dict(zip(_SUMS, row[2:], strict=True))} for row in found]
    for row in rows:
        row["cost_usd"], row["unconfirmed_usd"] = round(row["cost_usd"], 8), round(row["unconfirmed_usd"], 8)
    return {"rows": rows, **{name: round(sum(row[name] for row in rows), 8) for name in _SUMS}}


_COUNTS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")


def account_report(providers: tuple[str, ...], *, since_day: str, limit: int, before: str = "") -> dict:
    """H385: what used an account since *since_day*: sums by agent and purpose, and the last *limit*
    requests with their conversation. ``cost_usd`` is None where nobody knows the price; a request
    whose counts never came shows the most it can have cost as ``set_aside_usd``.

    *before* is the ``id`` of a request: the page holds what is older than it. ``older`` counts what
    is older than the page. Sums and total are of the whole period on every page. A request made
    while somebody reads moves nothing, since a page starts at a request and not at a number."""
    conn = _open_file(make=False)
    if conn is None:
        if before:
            raise UnknownRequest(before)
        return {"requests": [], "sums": [], "total": 0, "older": 0}
    marks = ",".join("?" * len(providers))
    where = f"FROM requests WHERE provider IN ({marks}) AND day >= ?"    # nosec B608 - only question marks
    asked = (*providers, since_day)
    page, start = where, asked
    try:
        with closing(conn):
            if before:
                last = conn.execute(f"SELECT at FROM requests WHERE provider IN ({marks}) AND id = ?",  # nosec B608
                                    (*providers, before)).fetchone()
                if last is None:
                    raise UnknownRequest(before)
                # Two requests can share a moment: the order below puts those by id.
                page, start = f"{where} AND (at < ? OR (at = ? AND id > ?))", (*asked, last[0], last[0], before)
            rows = conn.execute(
                "SELECT at, provider, model, session, agent, purpose, state, input_tokens, output_tokens,"
                f" cache_read_tokens, cache_write_tokens, cost_usd, bound_usd, id {page} ORDER BY at DESC, id LIMIT ?",  # nosec B608
                (*start, limit)).fetchall()
            left = conn.execute(f"SELECT COUNT(*) {page}", start).fetchone()[0]    # nosec B608
            sums = conn.execute(
                "SELECT purpose, agent, COUNT(*), SUM(state='refused'), SUM(input_tokens), SUM(output_tokens),"
                " SUM(cache_read_tokens), SUM(cache_write_tokens), COALESCE(SUM(CASE WHEN state='settled' THEN cost_usd"
                " END), 0.0), SUM(CASE state WHEN 'settled' THEN cost_usd IS NULL WHEN 'open' THEN 1 ELSE 0 END)"
                f" {where} GROUP BY purpose, agent ORDER BY 3 DESC, 1, 2", asked).fetchall()    # nosec B608
            total = conn.execute(f"SELECT COUNT(*) {where}", asked).fetchone()[0]    # nosec B608
    except sqlite3.Error as exc:
        raise LedgerUnavailable(type(exc).__name__) from exc
    return {
        "total": total, "older": max(0, left - len(rows)),
        "requests": [{"id": row[13], "at": row[0], "provider": row[1], "model": row[2], "session": row[3], "agent": row[4],
                      "purpose": row[5], "state": row[6], **dict(zip(_COUNTS, row[7:11], strict=True)),
                      "cost_usd": row[11], "set_aside_usd": row[12] if row[6] == OPEN else None} for row in rows],
        "sums": [{"purpose": row[0], "agent": row[1], "requests": row[2], "refused": row[3],
                  **dict(zip(_COUNTS, row[4:8], strict=True)), "cost_usd": round(row[8], 8), "cost_unknown": row[9]}
                 for row in sums],
    }


def forget_session(session: str) -> None:
    """The conversation was deleted: its requests stay counted, without its id."""
    conn = _open_file(make=False)
    if conn is None or not session:
        return
    try:
        with closing(conn), one_writer(conn):
            conn.execute("UPDATE requests SET session='' WHERE session=?", (session,))
    except sqlite3.Error as exc:
        raise LedgerUnavailable(type(exc).__name__) from exc


def days() -> list[str]:
    conn = _open_file(make=False)
    if conn is None:
        return []
    try:
        with closing(conn):
            return [row[0] for row in conn.execute("SELECT DISTINCT day FROM requests")]
    except sqlite3.Error as exc:
        raise LedgerUnavailable(type(exc).__name__) from exc


__all__ = ["LedgerUnavailable", "OverLimit", "UnknownRequest", "account_report", "admit", "admit_sync", "answered", "day_report", "days",
           "declare_price", "does_not_fit", "dollars", "follow", "forget_session", "in_flight", "never_sent", "note_route", "refused_midway",
           "set_path", "settle", "standing"]
