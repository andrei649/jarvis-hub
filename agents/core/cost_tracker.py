"""Token cost tracker — accumulates usage per agent, estimates USD cost.

Adversarial audit 2026-07-25 (ADV-078): three cost endpoints — GET /api/cost,
GET /api/analytics/cost and GET /api/admin/apm — read this meter, and NOTHING fed it.
``record()`` had no caller anywhere outside this module, so every one of them rendered a
confident 0.00 forever; and the store was process-memory only, so even once fed it would
reset at every boot and "what did this cost me last month" stayed unanswerable. The first
design partner cannot answer that question, and an unattended night-shift loop on a cloud
key had no ceiling and produced no signal anywhere.

Fixed in three parts: the orchestrator now records every agent turn with the model that
actually ran (see ``_record_interactions``); usage persists under the data root and is
kept per UTC day so a cap and a monthly answer are both possible; and
``daily_report()`` backs the ``llm.daily_cost_cap_usd`` check in the router.

Audit 2026-09-18: both halves of that fix were wrong about *which* model ran. The
orchestrator passed the agent's **configured** model, and `AgentConfig.model` defaults to
a local id no agents.yaml entry overrides, so every cloud turn priced at $0.00 — the meter
was fed and still read zero. And an id this table did not recognise fell through to the
`default` $3/$15 row, so the other failure mode invented money nobody could tell from a
measurement. The record site now carries the routed model (see ``_last_models`` in
``orchestrator.py``), and an unrecognised id is reported ``priced: False`` rather than
billed — the same distinction `llm/cost_estimator.py` already draws.
"""
import json
import logging
import math
import os
import tempfile
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path

from agents.core.extensions.store_lock import StoreLockError, locked_store

logger = logging.getLogger("jarvis.cost")

# What a caller records when it cannot name the model that ran. Deliberately NOT a price
# row: it matches no family here, so `_price_for` returns None and the call is counted in
# tokens but left out of the dollar figure. "The router never told us" and "it was free"
# are different answers, and only one of them is honest about a cloud turn.
UNPRICED_MODEL = "unknown"

# Price per 1M tokens (input/output), USD. These are *family* keys: `_price_for` falls
# back to the longest matching substring, so "claude-opus-5" and "claude-opus-4-8" both
# resolve to the "claude-opus" row without an entry per released model, while the more
# specific "gpt-4o-mini" still beats "gpt-4o". Exact per-model figures — and the
# provider source URLs — live in `agents/core/llm/cost_estimator.py`; a test pins each
# row below to that table's newest member so the two cannot drift apart silently.
#
# The `cached` rate on each row is the vendor's cache-read price, mirroring
# `cost_estimator.MODELS` so `test_price_tables_do_not_drift` still compares whole rows;
# `None` means the vendor publishes no cache-read rate, and those tokens are billed at the
# plain input rate. H363: a token the provider says it read from its cache is billed at the
# `cached` rate, and one it wrote there at `cost_estimator.cache_write_rate`, so a day's
# dollars are what the provider's own counters come to.
#
# Prices verified 2026-08-17. Three rows were priced for models retired months earlier:
# Haiku was on Haiku 3's $0.25/$1.25 (~4x under), Opus on Opus 3/4's $15/$75 (3x over),
# and gpt-4o on the superseded 2024-05-13 snapshot's $5/$15 (2x over). This meter is not
# cosmetic: `record()` feeds `spend_today_usd()`, which backs the
# `llm.daily_cost_cap_usd` check in the router.
MODEL_PRICES = {
    # A placeholder mid-tier rate for a caller that asks for it by name. It is NOT the
    # fallback for an id this table does not know — that fallback is what let an
    # unrecognised model invoice $3/$15 it had never been quoted (see `_price_for`).
    "default":         {"input": 3.00,  "output": 15.00, "cached": 0.3},
    # Anthropic
    "claude-fable":    {"input": 10.00, "output": 50.00, "cached": 1.0},
    "claude-mythos":   {"input": 10.00, "output": 50.00, "cached": 1.0},
    "claude-opus":     {"input": 5.00,  "output": 25.00, "cached": 0.5},
    "claude-sonnet":   {"input": 2.00,  "output": 10.00, "cached": 0.2},
    "claude-haiku":    {"input": 1.00,  "output": 5.00, "cached": 0.1},
    # Google Gemini. "gemini-pro" is the legacy catch-all and tracks 2.5 Pro.
    "gemini-pro":      {"input": 1.25,  "output": 10.00, "cached": 0.125},
    "gemini-2.5-pro":  {"input": 1.25,  "output": 10.00, "cached": 0.125},
    "gemini-3.1-pro":  {"input": 2.00,  "output": 12.00, "cached": None},
    "gemini-flash-lite": {"input": 0.25, "output": 1.50, "cached": 0.025},
    "gemini-flash":    {"input": 0.30,  "output": 2.50, "cached": 0.03},
    # OpenAI, via OpenRouter or an OpenAI-compatible base URL.
    "gpt-5-nano":      {"input": 0.05,  "output": 0.40, "cached": 0.005},
    "gpt-5-mini":      {"input": 0.25,  "output": 2.00, "cached": 0.025},
    "gpt-5-pro":       {"input": 15.00, "output": 120.00, "cached": None},
    "gpt-5":           {"input": 1.25,  "output": 10.00, "cached": 0.125},
    "gpt-4.1-nano":    {"input": 0.10,  "output": 0.40, "cached": 0.025},
    "gpt-4.1-mini":    {"input": 0.40,  "output": 1.60, "cached": 0.1},
    "gpt-4.1":         {"input": 2.00,  "output": 8.00, "cached": 0.5},
    "gpt-4o-mini":     {"input": 0.15,  "output": 0.60, "cached": 0.075},
    "gpt-4o":          {"input": 2.50,  "output": 10.00, "cached": 1.25},
    # Local backends bill nothing. Named explicitly because a local id such as
    # "google/gemma-4-31b-a4b" matches no family, and a measured $0.00 is the right
    # answer for it — what the caller in `orchestrator.py` documents ("A local route
    # prices at zero"). Without these rows it would now read *unpriced* instead, which
    # is true of an unknown cloud model but a needless caveat over a local one.
    "local":           {"input": 0.00,  "output": 0.00, "cached": 0.0},
    "gemma":           {"input": 0.00,  "output": 0.00, "cached": 0.0},
    "qwen":            {"input": 0.00,  "output": 0.00, "cached": 0.0},
    "deepseek":        {"input": 0.00,  "output": 0.00, "cached": 0.0},
    "llama":           {"input": 0.00,  "output": 0.00, "cached": 0.0},
    "mistral":         {"input": 0.00,  "output": 0.00, "cached": 0.0},
    "phi":             {"input": 0.00,  "output": 0.00, "cached": 0.0},
}

# The zero rows above are reachable by EXACT id only. They used to take part in the
# family-substring scan, and an id is not evidence of where a model ran: OpenRouter sells
# `deepseek/deepseek-chat`, `mistralai/mistral-large-latest`, `meta-llama/llama-3.3-70b-
# instruct` and `qwen/qwen3-max` for real money, all four contain a "local" family name,
# and all four metered at a *measured* $0.00 with `priced: True` — this module's headline
# bug, alive for a whole provider class and made worse by the flag asserting the figure
# was complete. They are reachable through `llm.compatible_provider` +
# `llm.compatible_model`, which is free text (`settings_db.py:138/140`).
_ZERO_FAMILIES = frozenset({"local", "gemma", "qwen", "deepseek", "llama", "mistral", "phi"})
_PAID_FAMILIES = tuple(k for k in MODEL_PRICES if k != "default" and k not in _ZERO_FAMILIES)

# Route names that mean cloud, for the meter and for `RunHistory.locality`, which asks
# `route_bills_nothing`: anything starting "cloud", plus the names below. Everything
# else that is non-blank is a local route — `local`, `local-deep`, `local-fallback`,
# `local-ollama`, `ollama-howard`. A BLANK route is "unknowable", never local; that is the same signal
# `_route_for_agent` reports and the reason it must not price at zero.
# `test_route_locality_agrees_with_run_history` pins the two readings together.
_CLOUD_ROUTE_NAMES = frozenset({"claude", "gemini", "hybrid-moa"})


def route_bills_nothing(route: str) -> bool:
    """True when the route says the turn ran on this box, so a measured $0.00 is right."""
    name = str(route or "").strip().lower()
    if not name:
        return False
    return not (name.startswith("cloud") or name in _CLOUD_ROUTE_NAMES)


def _route_locality(route: str) -> str:
    """Classify the measured route, never the model id or its quoted price."""
    name = str(route or "").strip().lower()
    # Every route to a model server of the owner's begins with "local" (``local-ollama`` is Ollama
    # beside LM Studio); a new one of that kind is not to read as an unpriced call.
    if name.startswith("local") or name in {"ollama-howard", "strict-local"}:
        return "local"
    if name.startswith("cloud") or name in _CLOUD_ROUTE_NAMES:
        return "cloud"
    return "unknown"


def _ollama_cloud(model: str) -> bool:
    from agents.core.llm.howard_model import cloud_name

    return cloud_name(str(model or ""))


def _valid_locality_slot(slot) -> bool:
    if not isinstance(slot, dict):
        return False
    counts = ("calls", "input_tokens", "output_tokens", "unpriced_calls")
    return (all(type(slot.get(key)) is int and slot[key] >= 0 for key in counts)
            and type(slot.get("cost_usd")) in (int, float)
            and math.isfinite(slot["cost_usd"]) and slot["cost_usd"] >= 0)


_lock = threading.RLock()
_usage: dict[str, dict] = defaultdict(
    # `unpriced_calls` counts the calls whose model this table could not price. It is a
    # counter rather than a flag because one agent mixes models across a session, and an
    # agent's `cost_usd` has to be readable as "the priced part of this, and N calls it
    # does not cover". An older rollup on disk simply has no key here and starts at 0 —
    # `_load_unlocked` only restores keys the entry already declares.
    # `models` is the per-(agent, model) tally. `model` alone is the LAST model the agent
    # ran, which is all the APM rollup used to have — so an agent that mixed models had
    # its whole lifetime bucketed under whichever id came last, and `unpriced_calls`
    # landed on a row naming a model that IS priced. The one thing the counter exists to
    # localise was the one thing it could not.
    # `unmeasured_calls` (H443) is not declared here: it appears on a row only once a
    # call was dispatched whose usage the provider never certified (a review cancelled or
    # failed mid-call) — spent, size unknown. See `record_unmeasured`.
    lambda: {"input_tokens": 0, "output_tokens": 0, "calls": 0, "model": "default",
             "cost_usd": 0.0, "unpriced_calls": 0, "models": {}, "localities": {}}
)
# Spend per UTC day, so a daily cap has something to read and last month is answerable.
_daily: dict[str, float] = defaultdict(float)
_daily_rows: dict[str, dict[str, dict]] = {}
_daily_unmeasured: dict[str, int] = {}
# H403: usage per conversation, split by purpose — the turns themselves ("turn") and the
# work done on the session's behalf after a reply, such as the background review
# ("background_review"), which runs outside the request's own receipt (`turn_usage`) and
# would otherwise be attributed to nobody. Bounded like `_daily`: a rollup, not a log.
_sessions: dict[str, dict] = {}
_MAX_SESSIONS = 500
_MAX_SESSION_ID = 200
# Mutable holder rather than a bare module boolean rebound from two functions via
# `global`. Same behaviour, one place that owns the flag, no rebinding — and it drops a
# CodeQL py/unused-global-variable alert on the old pattern. (The old variable WAS read;
# the alert was a false positive on the rebind, but the container reads better anyway.)
_state: dict[str, object] = {"loaded": False}
_state["failed"] = False
_state["reset"] = False
_state["reset_stamp"] = None
# Bounded: ~13 months of daily rows. The file is a rollup, not a log — it must not grow
# without limit on a box that runs for years.
_MAX_DAYS = 400
_MAX_DAILY_ROWS = 200
#: H363 — on a day's row only once a provider reported some: how many of its input tokens
#: were read from the provider's prompt cache, and how many were written to it.
_CACHE_COUNTS = ("cache_read_tokens", "cache_write_tokens")


class CostMeterUnavailable(ValueError):
    """The persisted meter cannot be trusted for a report or an enabled cap."""

    def __init__(self):
        super().__init__("cost_meter_unavailable")


#: H426 — calls whose rows are on their way into the ledger, per bill, as rows of a day's report.
#: The turn that made them is over, or about to be, and the daily limit already counts them.
_awaited: dict[object, list[dict]] = {}
#: Today's report as last read or written here: what :func:`limit_report` needs of it.
_known: dict | None = None
#: How long the daily limit waits for a ledger in use when nothing is known of today yet.
LIMIT_WAIT = 0.25


def expect(rows: list[dict]) -> object:
    """Count *rows* (arguments of :func:`record`) as spent until each has landed (:func:`landing`)."""
    waiting = []
    for row in rows:
        model, route, endpoint = row.get("model", UNPRICED_MODEL), row.get("route", ""), row.get("endpoint")
        cost, priced = _quote(row["input_tokens"], row["output_tokens"], model, route, endpoint, row.get("requests", ()))
        waiting.append({"route": str(route or ""), "model": _row_model(model, endpoint),
                        "locality": _route_locality(route), "calls": 1, "cost_usd": cost,
                        "unpriced_calls": int(not priced)})
    ticket = object()
    _awaited[ticket] = waiting
    return ticket


@contextmanager
def landing(ticket: object = None):
    """The next row of *ticket* is recorded in the body: a reader of the ledger sees it either
    there or on its way, not both."""
    with _lock:
        try:
            yield
        finally:
            if rows := _awaited.get(ticket):
                rows.pop(0)


def arrived(ticket: object) -> None:
    """Nothing of this bill is on its way any more."""
    _awaited.pop(ticket, None)


def limit_report() -> dict:
    """:func:`daily_report` of today for the daily limit, with the bills on their way into the
    ledger counted as if they were there. While the ledger is in use (a slow disk may keep it so)
    what was last seen of today stands for it, so the event loop does not wait. Raises
    ``CostMeterUnavailable`` when there is nothing for today."""
    waiting = _on_their_way()                   # read first: a row that lands in between counts twice, never not at all
    known = _known
    fresh = known is not None and known["today"] == _today() and not _state["failed"]
    if _lock.acquire(timeout=0 if fresh else LIMIT_WAIT):
        try:
            waiting, report = _on_their_way(), daily_report()
        finally:
            _lock.release()
    elif fresh:
        report = known
    else:
        raise CostMeterUnavailable()
    return _with_waiting(report, waiting) if waiting else report


def _on_their_way() -> list[dict]:
    return [row for rows in list(_awaited.values()) for row in list(rows)]


def _with_waiting(report: dict, waiting: list[dict]) -> dict:
    report = {**report, "today_usd": report["today_usd"] + sum(row["cost_usd"] for row in waiting),
              "today_unpriced_calls": report["today_unpriced_calls"] + sum(row["unpriced_calls"] for row in waiting)}
    if "rows" in report:
        rows = {(row["route"], row["model"], row["locality"]): dict(row) for row in report["rows"]}
        for row in waiting:
            slot = rows.setdefault((row["route"], row["model"], row["locality"]),
                                   {**row, "calls": 0, "cost_usd": 0.0, "unpriced_calls": 0})
            for name in ("calls", "cost_usd", "unpriced_calls"):
                slot[name] += row[name]
        report["rows"] = list(rows.values())
    return report


def _remember_unlocked() -> None:
    global _known
    today = _today()
    rows = []
    for key, slot in _daily_rows.get(today, {}).items():
        route, model, locality = json.loads(key)
        rows.append({"route": route, "model": model, "locality": locality,
                     **{name: slot[name] for name in ("calls", "cost_usd", "unpriced_calls")}})
    _known = {"today": today, "today_usd": round(_daily.get(today, 0.0), 6),
              "today_unpriced_calls": sum(row["unpriced_calls"] for row in rows), "rows": rows}


def _row_model(model: str, endpoint) -> str:
    """The model as a row names it: with the owner's endpoint that answered, where one did."""
    named = endpoint is not None and not isinstance(endpoint, str)
    return f"{endpoint[0]}/{model}" if named else str(model or UNPRICED_MODEL)


def _store_path() -> Path:
    from agents.core.paths import data_path
    return Path(data_path("cost_usage.json"))


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _valid_day(day: str) -> bool:
    try:
        return (len(day) == 10 and date.fromisoformat(day).isoformat() == day)
    except (TypeError, ValueError):
        return False


def _load_unlocked() -> None:
    if _state["loaded"]:
        return
    path = _store_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        _state["loaded"] = True
        return
    except (OSError, ValueError) as exc:
        raise CostMeterUnavailable() from exc
    if (not isinstance(raw, dict) or not isinstance(raw.get("agents", {}), dict)
            or not isinstance(raw.get("daily", {}), dict)
            or not isinstance(raw.get("sessions", {}), dict)
            or not isinstance(raw.get("daily_rows", {}), dict)
            or not isinstance(raw.get("daily_unmeasured", {}), dict)):
        raise CostMeterUnavailable()
    for day, spend in raw.get("daily", {}).items():
        if (not isinstance(day, str) or not _valid_day(day) or type(spend) not in (int, float)
                or not math.isfinite(spend) or spend < 0):
            raise CostMeterUnavailable()
    for agent, data in raw.get("agents", {}).items():
        if not isinstance(agent, str) or not isinstance(data, dict):
            raise CostMeterUnavailable()
        for name in ("calls", "input_tokens", "output_tokens", "unpriced_calls", UNMEASURED):
            value = data.get(name, 0)
            if type(value) is not int or value < 0:
                raise CostMeterUnavailable()
        cost = data.get("cost_usd", 0.0)
        if (type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0
                or not isinstance(data.get("models", {}), dict)):
            raise CostMeterUnavailable()
    for day, rows in raw.get("daily_rows", {}).items():
        if (not isinstance(day, str) or not _valid_day(day) or not isinstance(rows, dict)
                or len(rows) > _MAX_DAILY_ROWS + 1):
            raise CostMeterUnavailable()
        for key, row in rows.items():
            try:
                parts = json.loads(key)
                if not isinstance(parts, list) or len(parts) != 3:
                    raise ValueError("bad row key")
                route, model, locality = parts
            except (TypeError, ValueError):
                raise CostMeterUnavailable() from None
            if (not all(isinstance(value, str) for value in (route, model, locality))
                    or locality not in ("cloud", "local", "unknown")
                    or not _valid_locality_slot(row)):
                raise CostMeterUnavailable()
            sources = ("estimated_calls", "provider_usage_calls", "usage_source_unknown_calls")
            if (any(type(row.get(name, 0)) is not int or row.get(name, 0) < 0
                    for name in (*sources, *_CACHE_COUNTS))
                    or sum(row.get(name, 0) for name in sources) > row["calls"]):
                raise CostMeterUnavailable()
    for day, count in raw.get("daily_unmeasured", {}).items():
        if not isinstance(day, str) or not _valid_day(day) or type(count) is not int or count < 0:
            raise CostMeterUnavailable()
    _state["loaded"] = True
    for agent, data in (raw.get("agents") or {}).items():
        if isinstance(data, dict):
            restored = {k: v for k, v in data.items() if k in _usage[agent]}
            if "localities" in restored:
                localities = restored["localities"]
                restored["localities"] = ({name: slot for name, slot in localities.items()
                                            if name in ("local", "cloud", "unknown")
                                            and _valid_locality_slot(slot)}
                                           if isinstance(localities, dict) else {})
            _usage[agent].update(restored)
            if _unmeasured(data):
                _usage[agent][UNMEASURED] = _unmeasured(data)
    for day, spend in (raw.get("daily") or {}).items():
        _daily[day] = float(spend)
    _daily_rows.update(raw.get("daily_rows", {}))
    _daily_unmeasured.update(raw.get("daily_unmeasured", {}))
    sessions = raw.get("sessions")
    if isinstance(sessions, dict):
        for sid, data in sessions.items():
            row = _session_row(data)
            if row is not None:
                _sessions[str(sid)] = row


def _refresh_unlocked() -> None:
    """Reload the latest committed store while its sibling lock is held."""
    _usage.clear()
    _daily.clear()
    _daily_rows.clear()
    _daily_unmeasured.clear()
    _sessions.clear()
    _state["loaded"] = False
    _state["reset"] = False
    _state["reset_stamp"] = None
    _load_unlocked()


def _store_stamp():
    try:
        info = _store_path().stat()
        return info.st_ino, info.st_size, info.st_mtime_ns
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CostMeterUnavailable() from exc


def _current_unlocked() -> None:
    # reset() intentionally discards memory only until the next write or cold load.
    if not (_state["reset"] and _state["loaded"]
            and _store_stamp() == _state["reset_stamp"]):
        _refresh_unlocked()


_SESSION_COUNTS = ("calls", "input_tokens", "output_tokens", "cost_usd")
#: H443 — present on a row (an agent's, a session's, a purpose's) only when it is not 0.
UNMEASURED = "unmeasured_calls"
#: H236 — how many requests a session's calls were, present only when there are more of them.
REQUESTS = "requests"


def _unmeasured(part) -> int:
    value = part.get(UNMEASURED, 0) if isinstance(part, dict) else 0
    return value if type(value) is int and value > 0 else 0


def _session_row(data) -> dict | None:
    """A stored session row with every counter present and numeric (a hand-edited or
    older row starts the missing ones at 0, as the per-agent loader does), or None."""
    if not isinstance(data, dict) or not isinstance(data.get("purposes"), dict):
        return None

    def counts(part: dict) -> dict:
        out = {}
        for key in _SESSION_COUNTS:
            value = part.get(key, 0)
            out[key] = value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0
        if _unmeasured(part):
            out[UNMEASURED] = _unmeasured(part)
        if type(part.get(REQUESTS)) is int and part[REQUESTS] > out["calls"]:
            out[REQUESTS] = part[REQUESTS]
        # Absent in a row from before calls without a price were counted: not known, never 0.
        if type(part.get("unpriced_calls")) is int:
            out["unpriced_calls"] = part["unpriced_calls"]
        return out

    row = counts(data)
    updated = data.get("updated_at", 0.0)
    row["updated_at"] = float(updated) if isinstance(updated, (int, float)) else 0.0
    row["purposes"] = {str(name): counts(slot) for name, slot in data["purposes"].items()
                       if isinstance(slot, dict)}
    return row


def _save_unlocked() -> None:
    for day in sorted(set(_daily) | set(_daily_rows) | set(_daily_unmeasured))[:-_MAX_DAYS]:
        _daily.pop(day, None)
        _daily_rows.pop(day, None)
        _daily_unmeasured.pop(day, None)
    payload = {"agents": dict(_usage), "daily": dict(_daily), "sessions": dict(_sessions),
               "daily_rows": _daily_rows, "daily_unmeasured": _daily_unmeasured,
               "saved_at": time.time()}
    tmp = None
    try:
        path = _store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", delete=False) as handle:
            tmp = Path(handle.name)
            json.dump(payload, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        _state["reset"] = False
    except (OSError, ValueError) as exc:
        _state["failed"] = True
        logger.warning("cost usage not persisted")
        raise CostMeterUnavailable() from exc
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                logger.debug("cost usage temporary file cleanup failed")


def _day_cost_unlocked(day: str) -> tuple[float, float]:
    """One UTC day's dollars and the part of them its rows explain.

    `record` moves the day total by exactly what it moved the row, so the rows of a day
    recorded by this code never exceed its total. A ledger written while the two were
    rounded apart on every call can sit up to half a micro-dollar per call the other
    way: that is rounding, the larger figure is the one to hold a limit against, and
    only an excess beyond it is a ledger that cannot be trusted.
    """
    slots = _daily_rows.get(day, {}).values()
    total = round(_daily.get(day, 0.0), 6)
    detailed = round(sum(slot["cost_usd"] for slot in slots), 6)
    if detailed > total + 0.000001 + 0.0000005 * sum(slot["calls"] for slot in slots):
        raise CostMeterUnavailable()
    return max(total, detailed), detailed


def spend_today_usd() -> float:
    """Cloud spend recorded so far today (UTC). Backs the daily cap."""
    with _lock:
        if _state["failed"]:
            raise CostMeterUnavailable()
        try:
            with locked_store(_store_path()):
                _current_unlocked()
                return _day_cost_unlocked(_today())[0]
        except StoreLockError as exc:
            raise CostMeterUnavailable() from exc


def daily_report(day: str | None = None) -> dict:
    """Dated UTC spend, preserving older aggregate-only dollars as legacy_usd.

    The caller validates a supplied ISO date. A missing day is an unrecorded day,
    not evidence of zero usage outside this meter.
    """
    with _lock:
        if _state["failed"]:
            raise CostMeterUnavailable()
        try:
            with locked_store(_store_path()):
                _current_unlocked()
                today = _today()
                selected = today if day is None else day
                days = sorted(set(_daily) | set(_daily_rows) | set(_daily_unmeasured) | {today},
                              reverse=True)
                rows = []
                for key, slot in _daily_rows.get(selected, {}).items():
                    route, model, locality = json.loads(key)
                    unknown = slot["calls"] - slot.get("estimated_calls", 0) - slot.get("provider_usage_calls", 0)
                    rows.append({"route": route, "model": model, "locality": locality,
                                 **slot, "estimated_calls": slot.get("estimated_calls", 0),
                                 "provider_usage_calls": slot.get("provider_usage_calls", 0),
                                 "usage_source_unknown_calls": unknown})
                rows.sort(key=lambda row: (row["route"], row["model"], row["locality"]))
                total, detailed = _day_cost_unlocked(selected)
                unpriced = sum(slot["unpriced_calls"] for slot in _daily_rows.get(today, {}).values())
                _remember_unlocked()
                return {"today": today, "today_usd": _day_cost_unlocked(today)[0],
                        "today_unpriced_calls": unpriced,
                        "day": selected, "days": days,
                        "recorded": selected in _daily or selected in _daily_rows
                        or selected in _daily_unmeasured,
                        "cost_usd": total, "legacy_usd": round(max(0.0, total - detailed), 6),
                        "unpriced_calls": sum(row["unpriced_calls"] for row in rows),
                        "unmeasured_calls": _daily_unmeasured.get(selected, 0), "rows": rows}
        except StoreLockError as exc:
            raise CostMeterUnavailable() from exc


def period_report(days: int) -> dict:
    """H417 — the last *days* UTC days, today included, from one reading of the ledger:
    ``by_day`` (every day of the period, oldest first, ``recorded`` false for one the ledger
    has nothing for) and ``by_model`` (one row for a model, its route and where it ran).

    A day's cost is the ledger's own total. It can be more than its rows add up to, since the
    oldest days were kept as an amount only; ``cost_usd`` of the period is the sum of the days.

    H143 — where the token counts came from is counted per call: ``provider_usage_calls`` (the
    provider said them), ``estimated_calls`` (counted here) and ``usage_source_unknown_calls``
    (recorded before that was kept). ``legacy_usd`` is the part of a day's cost nothing else is
    known of. ``tokens_recorded`` is false for a day that has only such an amount or only calls
    nobody measured: its tokens are not known, which is not zero. ``tokens_by_place`` splits a
    day's tokens by where the model ran."""
    from datetime import date, timedelta

    sources = ("provider_usage_calls", "estimated_calls", "usage_source_unknown_calls")
    fields = ("calls", "input_tokens", "output_tokens", "cost_usd", "unpriced_calls", *sources)
    with _lock:
        if _state["failed"]:
            raise CostMeterUnavailable()
        try:
            with locked_store(_store_path()):
                _current_unlocked()
                last = date.fromisoformat(_today())
                by_day, by_model = [], {}
                for back in range(days - 1, -1, -1):
                    day = (last - timedelta(days=back)).isoformat()
                    slots = _daily_rows.get(day, {})
                    row = {"day": day, **dict.fromkeys(fields, 0),
                           "unmeasured_calls": _daily_unmeasured.get(day, 0),
                           "recorded": day in _daily or day in _daily_rows or day in _daily_unmeasured,
                           "tokens_recorded": bool(slots), "tokens_by_place": {"local": 0, "cloud": 0, "unknown": 0}}
                    for key, kept in slots.items():
                        route, model, locality = json.loads(key)
                        slot = {**dict.fromkeys(sources, 0), **kept}
                        # A row from before the source was kept says nothing about its calls.
                        slot["usage_source_unknown_calls"] = (
                            slot["calls"] - slot["provider_usage_calls"] - slot["estimated_calls"])
                        row["tokens_by_place"][locality] += slot["input_tokens"] + slot["output_tokens"]
                        total = by_model.setdefault((route, model, locality), {
                            "route": route, "model": model, "locality": locality, **dict.fromkeys(fields, 0)})
                        for name in fields:
                            row[name] += slot[name]
                            total[name] += slot[name]
                    detailed, row["cost_usd"] = row["cost_usd"], round(max(row["cost_usd"], _daily.get(day, 0.0)), 6)
                    row["legacy_usd"] = round(max(0.0, row["cost_usd"] - detailed), 6)
                    by_day.append(row)
        except StoreLockError as exc:
            raise CostMeterUnavailable() from exc
    for row in by_model.values():
        row["cost_usd"] = round(row["cost_usd"], 6)
    totals = {name: sum(row[name] for row in by_day) for name in (*fields, "unmeasured_calls", "legacy_usd")}
    for name in ("cost_usd", "legacy_usd"):
        totals[name] = round(totals[name], 6)
    totals["recorded_days"] = sum(row["recorded"] for row in by_day)
    totals["days_without_tokens"] = sum(row["recorded"] and not row["tokens_recorded"] for row in by_day)
    rows = sorted(by_model.values(), key=lambda row: (-row["calls"], row["model"], row["route"], row["locality"]))
    return {"totals": totals, "by_day": by_day, "by_model": rows}


def ledger_health() -> dict:
    """H047 — is the ledger itself kept? ``ok`` is false once a call could not be recorded or
    the file cannot be read; ``since`` is its first day and ``last_write`` the file's own time."""
    with _lock:
        ok, since = not _state["failed"], None
        try:
            with locked_store(_store_path()):
                _current_unlocked()
                since = min(set(_daily) | set(_daily_rows) | set(_daily_unmeasured), default=None)
        except (CostMeterUnavailable, StoreLockError):
            ok = False
    try:
        written = _store_path().stat().st_mtime
    except OSError:
        written = None
    return {"ok": ok, "since": since, "last_write": written}


def daily_spend() -> dict[str, float]:
    """Per-UTC-day spend, oldest first — what makes 'last month' answerable."""
    with _lock:
        _load_unlocked()
        return {day: round(v, 6) for day, v in sorted(_daily.items())}


def _exact_prices() -> dict:
    """The per-model table from `llm/cost_estimator.py`, imported lazily.

    Lazy because `cost_tracker` is imported very early (the orchestrator pulls it in at
    turn time) and the LLM package drags in env/config; deferring keeps import order the
    same as before this table was consulted.
    """
    try:
        from agents.core.llm.cost_estimator import MODELS
    except Exception:  # pragma: no cover - defensive; family table still prices the call
        logger.debug("exact price table unavailable", exc_info=True)
        return {}
    return MODELS


def _price_for(model: str, route: str = "", provider: str = "", prompt_tokens: int = 0) -> dict | None:
    """Price row for a model id, most specific source first — or ``None`` if unpriced.

    1. an exact row in this module's family table (covers "default", "local");
    2. an exact row in the per-model table — **version-aware**, and the reason a
       generation-specific price is never flattened by its family;
    3. the **longest** matching PAID family substring.

    Step 0, ahead of all of them: a route that says the turn ran on this box prices at a
    measured $0.00 whatever the id was. That is the only reading that is evidence rather
    than a guess — the zero rows no longer take part in step 3, because
    `deepseek/deepseek-chat`, `mistralai/mistral-large-latest`,
    `meta-llama/llama-3.3-70b-instruct` and `qwen/qwen3-max` are all billed OpenRouter
    models that contain a "local" family name, and all four used to meter at a measured
    $0.00 with `priced: True`. A caller that names a zero row exactly still gets it.

    Next, when the caller knows the cloud *provider* that bills, comes that provider's price for
    exactly this model and a request of *prompt_tokens* (`cost_estimator.price_row`, H369): the
    per-model table or the hub's model list. Steps 1 to 3 know one price for every size, so at such a
    provider a request too long for them (`TABLE_UP_TO`) has no known price, rather than one that may
    be too low.

    Steps 1 and 2 try the id as given and then with the vendor segment stripped, because
    a routed cloud id arrives as "vendor/model" often enough that matching only the full
    string sent every one of them to the coarse family row.

    Steps 2 and 3 both matter. A single coarse family row cannot price two live
    generations at once: Sonnet 5 is $2/$10 while Sonnet 4.5/4.6 remain $3/$15, so
    resolving "claude-sonnet-4-6" through the `claude-sonnet` row would under-bill it by
    a third. The exact table settles those; the family row only catches ids nobody has
    priced yet, so an unrecognised "claude-sonnet-*" still meters as *something*.

    Longest-match on step 3, not first-match: the old `next(...)` took whichever family
    happened to be inserted first, so "gpt-4o-mini-2024-07-18" billed at the `gpt-4o`
    rate purely because that row sat higher in the literal. The more specific family is
    always the longer string ("gpt-4o-mini" > "gpt-4o").

    There is deliberately no step 4. An id that matches no provider family is not a
    $3/$15 model — it is a model nobody here has priced, and `default` as a last resort
    turned that into a confident invoice figure an owner could not distinguish from a
    measured one. `record()` counts those calls and leaves them out of the dollars; the
    `default` row survives only for a caller that asks for it BY NAME, which is a
    request for a placeholder rate, not a failed lookup. An empty/missing model id is a
    failed lookup, not a request, so it resolves to `UNPRICED_MODEL`.
    """
    if _route_locality(route) == "local":
        # The route is the only thing that actually knows whether money moved, and it
        # outranks every id-shaped guess below: `deepseek/deepseek-chat` is a paid
        # OpenRouter model and `deepseek-r1:7b` is an Ollama tag, and no amount of
        # reading the string tells them apart. The one exception: a model that Ollama hands
        # to its own cloud, chosen beside the main server, has a price that nobody here knows.
        if str(route).strip().lower() == "local-ollama" and _ollama_cloud(model):
            return None
        return MODEL_PRICES["local"]
    if provider and model:
        try:
            from agents.core.llm.cost_estimator import TABLE_UP_TO, price_record, price_row

            known, exact = price_record(provider, model), price_row(provider, model, prompt_tokens)
        except Exception:  # noqa: BLE001 — a call nobody can price is counted as one
            logger.warning("the model list could not price a call", exc_info=True)
            return None
        # H385: at the portal only the account's own list knows a price; a family's would be a guess.
        if known is not None or prompt_tokens > TABLE_UP_TO or provider == "nous-portal":
            return exact
    return _table_price(model, route)


def _table_price(model: str, route: str) -> dict | None:
    """Steps 1 to 3 of :func:`_price_for`, with the price of a cache write (H363)."""
    from agents.core.llm.cost_estimator import cache_write_rate

    row = _table_row(model, route)
    return row if row is None else {**row, "cache_write": cache_write_rate("", model, row["input"])}


def _table_row(model: str, route: str) -> dict | None:
    key = (model or UNPRICED_MODEL).lower()
    # A routed cloud id usually arrives vendor-prefixed — "anthropic/claude-sonnet-4-5",
    # "openai/gpt-4o-2024-05-13" — and an exact row keyed on the bare id was never found,
    # so the coarse family row won and under-billed Sonnet 4.5 by a third: exactly what
    # the docstring below says cannot happen, on the hub's own default Claude model.
    # `context_compressor` strips the segment before matching for the same reason.
    candidates = [key]
    if "/" in key:
        candidates.append(key.rsplit("/", 1)[-1])
    per_model_table = _exact_prices()
    for candidate in candidates:
        exact = MODEL_PRICES.get(candidate)
        if exact is not None and (candidate not in _ZERO_FAMILIES
                                  or _route_locality(route) == "local"):
            return exact
        per_model = per_model_table.get(candidate)
        if (per_model is not None
                and ((per_model["input"] or per_model["output"])
                     or _route_locality(route) == "local")):
            return per_model
    matches = [k for k in _PAID_FAMILIES if k in key]
    if not matches:
        return None
    return MODEL_PRICES[max(matches, key=len)]


def _prompt_cost(price: dict, prompt: int, read: int, wrote: int) -> tuple[float, bool]:
    """What *prompt* tokens cost of which the provider read *read* from its cache and wrote *wrote*
    to it, and whether that is all of it. A price of one rate for every input token (an owner's
    endpoint) has no ``cached``; a vendor that publishes no such rate gives no discount."""
    paid_in = price["input"]
    cached = price.get("cached")
    to_write = price.get("cache_write")
    amount = ((prompt - read - wrote) * paid_in + read * (paid_in if cached is None else cached)
              + wrote * (paid_in if to_write is None else to_write))
    return amount / 1_000_000, not (wrote and paid_in and to_write is None and "cached" in price)


def _cost_of(price_of_size, input_tokens: int, output_tokens: int, requests) -> tuple[float, bool]:
    """The cost of these tokens, and whether it is all of it. A vendor may ask more for a long
    request, so each of *requests*, as ``TokenUsage.each`` has them, has the price of its own size, and
    of its own share read from the vendor's cache. Tokens that belong to no named request are
    priced as uncached ones of the longest request they can be part of."""
    requests = [(*row, 0, 0)[:4] for row in requests]
    rest = [input_tokens - sum(row[0] for row in requests), output_tokens - sum(row[1] for row in requests)]
    if min(rest) < 0:
        requests, rest = (), [input_tokens, output_tokens]
    parts = [(row[0], *row) for row in requests]
    if any(rest) or not parts:
        parts.append((max([rest[0], *(part[0] for part in parts)]), *rest, 0, 0))
    cost, known = 0.0, True
    for size, prompt, output, read, wrote in parts:
        price = price_of_size(size)
        if price is None:
            known = False
        else:
            paid, whole = _prompt_cost(price, prompt, read, wrote)
            cost += paid + output / 1_000_000 * price["output"]
            known = known and whole
    return cost, known


def _quote(input_tokens: int, output_tokens: int, model: str, route: str, endpoint, requests) -> tuple[float, bool]:
    """What one call costs, and whether that is the whole price."""
    provider = endpoint if isinstance(endpoint, str) else ""
    named = None if isinstance(endpoint, str) else endpoint
    if named is not None:
        model = f"{named[0]}/{model}"
    return _cost_of(
        (lambda size: _price_for(model, route, provider, size)) if named is None else (lambda _size: named[1]),
        input_tokens, output_tokens, requests)


def _record_unlocked(agent_name: str, input_tokens: int, output_tokens: int,
                     model: str = UNPRICED_MODEL, route: str = "", *,
                     session_id: str = "", purpose: str = "",
                     provider_usage: bool | None = None,
                     endpoint: tuple[str, dict | None] | str | None = None,
                     requests: tuple[tuple[int, ...], ...] = ()) -> dict:
    """Record token usage for an agent, pricing each call at its own model.

    Returns the call as it was metered, so what a page says about one turn is the amount
    that is in this ledger.

    ``endpoint`` is ``(identity, declared price)`` for a call an owner's named endpoint
    answered. Two of them may serve one model name, so the row names the endpoint, and the
    price is the declared one or unknown: a vendor's list says nothing about them. A plain
    string is the id of the built-in cloud provider that answered, whose own price is used.

    ``requests`` is the ``TokenUsage.each`` of these counts: the prompt and output size of each request,
    and how much of the prompt was read from the vendor's cache and written to it. Without it they
    are priced as one uncached request, which can only choose the higher price (H369, H363).

    H403: a call made for a conversation also names it — ``session_id`` with the
    ``purpose`` it served ("turn" when unsaid; "background_review" for the per-turn
    review, which runs after the reply and outside its receipt) — so what a session cost,
    reviews included, is readable through ``session_usage``. An unnamed session is the
    per-agent rollup alone, as before.

    Cost is accumulated per call so mixed local+cloud usage is priced correctly.
    Previously only the last model was retained and get_summary() re-priced the
    agent's whole cumulative token count at that one model's rate — a single
    cloud call would re-bill millions of prior local (free) tokens at cloud rates.

    `model` must be the model that ACTUALLY ran, not the agent's configured one and not
    a route name: a route name ("cloud", "cloud-flash") matches no family row, and
    pricing one through this table used to land on `default` — $3/$15 for a Flash call
    that really costs $0.30/$2.50 on the Flash row this router binds — so the placeholder
    was over 4x the input rate and 6x the output one, not the "~4x" first written. A caller that cannot name the model passes
    ``UNPRICED_MODEL``, which is also this argument's default: saying nothing is not a
    request for the placeholder rate the way naming "default" is, and it used to bill
    $3/$15 all the same. Either way the tokens are still counted; only the dollars are
    withheld.
    """
    with _lock:
        _load_unlocked()
        # What is known of a call that is only partly priced still counts toward the daily limit.
        call_cost, priced = _quote(input_tokens, output_tokens, model, route, endpoint, requests)
        if endpoint is not None and not isinstance(endpoint, str):
            model = f"{endpoint[0]}/{model}"
        entry = _usage[agent_name]
        if entry["calls"] and not entry.get("models"):
            # The pre-model rollup named only its last model. Preserve that
            # approximate bucket before this call replaces `entry["model"]`.
            entry["models"] = {entry.get("model", UNPRICED_MODEL): {
                "calls": entry["calls"], "input_tokens": entry["input_tokens"],
                "output_tokens": entry["output_tokens"], "cost_usd": entry["cost_usd"],
                "unpriced_calls": entry.get("unpriced_calls", 0),
                "estimated_from_last_model": True}}
        entry["input_tokens"] += input_tokens
        entry["output_tokens"] += output_tokens
        entry["calls"] += 1
        entry["model"] = model
        cached = [sum((*item, 0, 0)[place] for item in requests) for place in (2, 3)]
        if not priced:
            logger.debug("model %r (route %r) has no known price for this call", model, route)
            entry["unpriced_calls"] += 1
        entry["cost_usd"] = round(entry["cost_usd"] + call_cost, 6)
        # Per-(agent, model), so the APM rollup can name the model that is missing a
        # price instead of the one that happened to run last.
        slot = entry.setdefault("models", {}).setdefault(
            str(model or UNPRICED_MODEL),
            {"calls": 0, "input_tokens": 0, "output_tokens": 0,
             "cost_usd": 0.0, "unpriced_calls": 0},
        )
        slot["calls"] += 1
        slot["input_tokens"] += input_tokens
        slot["output_tokens"] += output_tokens
        slot["cost_usd"] = round(slot["cost_usd"] + call_cost, 6)
        if not priced:
            slot["unpriced_calls"] += 1
        location = entry.setdefault("localities", {}).setdefault(
            _route_locality(route),
            {"calls": 0, "input_tokens": 0, "output_tokens": 0,
             "cost_usd": 0.0, "unpriced_calls": 0},
        )
        location["calls"] += 1
        location["input_tokens"] += input_tokens
        location["output_tokens"] += output_tokens
        location["cost_usd"] = round(location["cost_usd"] + call_cost, 6)
        if not priced:
            location["unpriced_calls"] += 1
        day = _today()
        rows = _daily_rows.setdefault(day, {})
        locality = _route_locality(route)
        key = json.dumps([str(route or ""), str(model or UNPRICED_MODEL), locality])
        if key not in rows and len(rows) >= _MAX_DAILY_ROWS:
            key = json.dumps(["other", "other", "unknown"])
        row = rows.setdefault(key, {"calls": 0, "input_tokens": 0, "output_tokens": 0,
                                    "cost_usd": 0.0, "unpriced_calls": 0,
                                    "estimated_calls": 0, "provider_usage_calls": 0,
                                    "usage_source_unknown_calls": 0})
        row["calls"] += 1
        source = ("provider_usage_calls" if provider_usage is True else
                  "estimated_calls" if provider_usage is False else "usage_source_unknown_calls")
        row[source] = row.get(source, 0) + 1
        row["input_tokens"] += input_tokens
        row["output_tokens"] += output_tokens
        for name, count in zip(_CACHE_COUNTS, cached, strict=True):
            if count:
                row[name] = row.get(name, 0) + count
        before = row["cost_usd"]
        row["cost_usd"] = round(before + call_cost, 6)
        # The day total moves by what its row moved, not by a rounding of its own: two
        # separately rounded sums drift apart, and `daily_report` refused the whole day.
        if row["cost_usd"] != before:
            _daily[day] = round(_daily[day] + (row["cost_usd"] - before), 6)
        if not priced:
            row["unpriced_calls"] += 1
        _record_session_unlocked(session_id, purpose, input_tokens, output_tokens, call_cost,
                                 priced=priced, requests=len(requests))
        _save_unlocked()
        _remember_unlocked()
        return {"model": model, "locality": locality, "input_tokens": input_tokens,
                "output_tokens": output_tokens, "cost_usd": call_cost, "priced": priced, "day": day}


def record(agent_name: str, input_tokens: int, output_tokens: int,
           model: str = UNPRICED_MODEL, route: str = "", *,
           session_id: str = "", purpose: str = "",
           provider_usage: bool | None = None,
           endpoint: tuple[str, dict | None] | str | None = None,
           requests: tuple[tuple[int, ...], ...] = ()) -> dict | None:
    """Record one call after refreshing the shared ledger, and return it as it was metered;
    None when the ledger could not take it. Failures leave chat usable."""
    with _lock:
        try:
            with locked_store(_store_path()):
                _current_unlocked()
                return _record_unlocked(agent_name, input_tokens, output_tokens, model, route,
                                        session_id=session_id, purpose=purpose,
                                        provider_usage=provider_usage, endpoint=endpoint, requests=requests)
        except (CostMeterUnavailable, StoreLockError):
            _state["failed"] = True
            logger.warning("cost meter unavailable for recorded call")
            return None


def _session_slot_unlocked(session_id, purpose) -> tuple[dict, dict] | None:
    """The session's row and its purpose's slot, made when missing; the oldest rows go
    first when the table is full. A malformed id is no session."""
    if not isinstance(session_id, str) or not 1 <= len(session_id) <= _MAX_SESSION_ID:
        return None
    name = str(purpose or "turn")[:64]
    row = _sessions.get(session_id)
    if row is None:
        if len(_sessions) >= _MAX_SESSIONS:
            for stale in sorted(_sessions, key=lambda k: _sessions[k].get("updated_at", 0.0))[
                    :len(_sessions) - _MAX_SESSIONS + 1]:
                _sessions.pop(stale, None)
        row = _sessions[session_id] = {"input_tokens": 0, "output_tokens": 0, "calls": 0,
                                       "cost_usd": 0.0, "unpriced_calls": 0, "purposes": {}, "updated_at": 0.0}
    slot = row["purposes"].setdefault(
        name, {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
    return row, slot


def _record_session_unlocked(session_id, purpose, input_tokens: int, output_tokens: int,
                             call_cost: float, *, priced: bool = True, requests: int = 1) -> None:
    """Add one call to its session's row, under its purpose. H438: a call nobody here has a
    price for is counted as ``unpriced_calls``, so its session's cost is not taken for all of it.
    H236: an answer that used tools asked its model several times; ``requests`` is there once a row
    holds more of them than calls."""
    parts = _session_slot_unlocked(session_id, purpose)
    if parts is None:
        return
    for part in parts:
        asked = part.get(REQUESTS, part["calls"]) + max(1, requests)
        part["calls"] += 1
        if asked > part["calls"]:
            part[REQUESTS] = asked
        part["input_tokens"] += input_tokens
        part["output_tokens"] += output_tokens
        part["cost_usd"] = round(part["cost_usd"] + call_cost, 6)
        if not priced:
            part["unpriced_calls"] = part.get("unpriced_calls", 0) + 1
    parts[0]["updated_at"] = time.time()


def _record_unmeasured_unlocked(agent_name: str, *, session_id: str = "", purpose: str = "", calls: int = 1) -> None:
    """H443 — *calls* that were dispatched and whose usage the provider never certified
    (a background review cancelled or failed mid-call). They are counted, on the agent's
    row and on its session's row under its purpose, as ``unmeasured_calls``: the tokens
    and the cost stay what was measured, never a guess."""
    if type(calls) is not int or calls < 1:
        return
    with _lock:
        _load_unlocked()
        entry = _usage[agent_name]
        entry[UNMEASURED] = _unmeasured(entry) + calls
        day = _today()
        _daily_unmeasured[day] = _daily_unmeasured.get(day, 0) + calls
        parts = _session_slot_unlocked(session_id, purpose)
        if parts is not None:
            for part in parts:
                part[UNMEASURED] = _unmeasured(part) + calls
            parts[0]["updated_at"] = time.time()
        _save_unlocked()


def record_unmeasured(agent_name: str, *, session_id: str = "", purpose: str = "", calls: int = 1) -> None:
    if type(calls) is not int or calls < 1:
        return
    with _lock:
        try:
            with locked_store(_store_path()):
                _current_unlocked()
                _record_unmeasured_unlocked(agent_name, session_id=session_id,
                                            purpose=purpose, calls=calls)
        except (CostMeterUnavailable, StoreLockError):
            _state["failed"] = True
            logger.warning("cost meter unavailable for unmeasured call")


def session_usage(session_id: str) -> dict | None:
    """H403 — what one conversation has used so far, in all and by purpose (``"turn"``,
    ``"background_review"``), or ``None`` for a session the ledger has no row for."""
    with _lock:
        _load_unlocked()
        row = _sessions.get(session_id) if isinstance(session_id, str) else None
        if row is None:
            return None
        return {**{k: v for k, v in row.items() if k != "purposes"},
                "purposes": {name: dict(slot) for name, slot in row["purposes"].items()}}


def get_summary() -> dict:
    """Return per-agent usage + cost estimates (cost accumulated at record time).

    Each agent carries `priced`, mirroring `llm/cost_estimator.estimate_cost`: False
    means at least one of this agent's calls ran on a model nobody here has priced, so
    its `cost_usd` covers less than its tokens. `unpriced_calls` at the top level is how
    many such calls the whole figure is missing — a surface that prints a currency
    amount has to be able to say "plus N turns we cannot price".

    Loads the persisted rollup first. Without that, every surface built on this —
    `/api/cost`, `/api/analytics/cost`, `/api/admin/apm` — answered `total_cost_usd:
    0.0, unpriced_calls: 0` after a restart until some other call happened to fault the
    file in through `record()` or `spend_today_usd()`. A confident zero for spend that
    is sitting on disk is the same lie this module was written to stop telling.
    """
    with _lock:
        _load_unlocked()
        result = {}
        total_cost = 0.0
        total_unpriced = 0
        for agent, data in _usage.items():
            cost = round(data["cost_usd"], 6)
            unpriced = int(data.get("unpriced_calls", 0))
            total_cost += cost
            total_unpriced += unpriced
            # `models` is an internal tally, not part of this surface's published
            # shape — `apm_summary` reads `_usage` for it.
            result[agent] = {k: v for k, v in data.items() if k not in ("models", "localities")}
            result[agent].update(cost_usd=cost, priced=unpriced == 0)
        return {"agents": result, "total_cost_usd": round(total_cost, 6),
                "unpriced_calls": total_unpriced}


def apm_summary() -> dict:
    """H10.16 — org-wide APM rollup: totals + per-agent + per-model breakdown.

    Built on get_summary() (per-agent tokens + $). Adds organization totals and
    a per-model aggregation for the Admin APM dashboard.

    `unpriced_calls` rides along at every level for the reason get_summary() gives: the
    dashboard renders a dollar figure, and it must be able to say how many runs that
    figure does not cover. On the per-model breakdown it also localises the gap — the
    row that cannot be priced is the row naming the model to add to the table.

    That localisation is only true because `by_model` is built from the per-(agent,
    model) tally. Built from the agent's LAST model — which is what `data["model"]`
    holds, and what this did before — an agent that ran `grok-4.6` and then
    `claude-sonnet-5` produced ONE row, named `claude-sonnet-5`, carrying the unpriced
    count: the model actually missing from the table had no row at all, and the row that
    said "unpriced" named a model that is priced. An operator following the dashboard
    would have added a price for a model that already had one. Mixing models inside one
    agent is exactly the case `unpriced_calls` was made a counter rather than a flag for.

    A rollup written before this carries no per-model tally. Those agents fall back to
    the old single-row shape rather than vanishing from the breakdown, and the fallback
    row is marked `estimated_from_last_model` so a reader is not told the localisation
    holds for it.
    """
    with _lock:
        _load_unlocked()
        # One immutable point-in-time copy: record() can update the same agent and
        # model while a dashboard read is running. Totals and every split use this.
        snapshot = {agent: deepcopy(data) for agent, data in _usage.items()}
    agents = snapshot
    tallies = {agent: data.get("models") or {} for agent, data in snapshot.items()}
    locality_tallies = {agent: data.get("localities") for agent, data in snapshot.items()}

    totals = {"runs": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
              "unpriced_calls": 0}
    by_model: dict[str, dict] = {}
    by_agent = []
    by_locality = {
        name: {"runs": 0, "input_tokens": 0, "output_tokens": 0,
               "cost_usd": 0.0, "unpriced_calls": 0}
        for name in ("local", "cloud", "unknown")
    }

    for agent, data in agents.items():
        runs = data.get("calls", 0)
        in_tok = data.get("input_tokens", 0)
        out_tok = data.get("output_tokens", 0)
        cost = round(data.get("cost_usd", 0.0), 6)
        model = data.get("model", "default")
        unpriced = int(data.get("unpriced_calls", 0))

        totals["runs"] += runs
        totals["input_tokens"] += in_tok
        totals["output_tokens"] += out_tok
        totals["cost_usd"] = round(totals["cost_usd"] + cost, 6)
        totals["unpriced_calls"] += unpriced

        by_agent.append({
            "agent": agent, "model": model, "runs": runs,
            "input_tokens": in_tok, "output_tokens": out_tok, "cost_usd": cost,
            "unpriced_calls": unpriced, "priced": unpriced == 0,
        })

        # Old rollups have no route evidence. Corrupt or overfull locality data
        # cannot turn old tokens into a local/cloud claim; keep its remainder unknown.
        known = {}
        raw_localities = locality_tallies.get(agent)
        if isinstance(raw_localities, dict):
            for name in ("local", "cloud", "unknown"):
                slot = raw_localities.get(name)
                if not isinstance(slot, dict):
                    continue
                fields = {"runs": slot.get("calls"), "input_tokens": slot.get("input_tokens"),
                          "output_tokens": slot.get("output_tokens"),
                          "cost_usd": slot.get("cost_usd"),
                          "unpriced_calls": slot.get("unpriced_calls")}
                if _valid_locality_slot(slot):
                    known[name] = fields
        limits = {"runs": runs, "input_tokens": in_tok, "output_tokens": out_tok,
                  "cost_usd": cost, "unpriced_calls": unpriced}
        if any(sum(slot[key] for slot in known.values()) > limit + (1e-6 if key == "cost_usd" else 0)
               for key, limit in limits.items()):
            known = {}
        remainder = {key: max(0, limit - sum(slot[key] for slot in known.values()))
                     for key, limit in limits.items()}
        for name, slot in (*known.items(), ("unknown", remainder)):
            target = by_locality[name]
            for key, value in slot.items():
                target[key] += value
                if key == "cost_usd":
                    target[key] = round(target[key], 6)

        per_model = dict(tallies.get(agent) or {
            model: {"calls": runs, "input_tokens": in_tok, "output_tokens": out_tok,
                    "cost_usd": cost, "unpriced_calls": unpriced,
                    "estimated_from_last_model": True},
        })
        if tallies.get(agent):
            residual = {
                "calls": runs - sum(int(slot.get("calls", 0)) for slot in per_model.values()),
                "input_tokens": in_tok - sum(int(slot.get("input_tokens", 0)) for slot in per_model.values()),
                "output_tokens": out_tok - sum(int(slot.get("output_tokens", 0)) for slot in per_model.values()),
                "cost_usd": round(cost - sum(float(slot.get("cost_usd", 0.0)) for slot in per_model.values()), 6),
                "unpriced_calls": unpriced - sum(int(slot.get("unpriced_calls", 0)) for slot in per_model.values()),
            }
            if any(value > 0 for value in residual.values()) and all(value >= 0 for value in residual.values()):
                residual["legacy_unattributed"] = True
                per_model["unknown legacy model"] = residual
        for model_id, slot in per_model.items():
            m = by_model.setdefault(
                model_id, {"model": model_id, "runs": 0, "input_tokens": 0,
                           "output_tokens": 0, "cost_usd": 0.0, "unpriced_calls": 0},
            )
            m["runs"] += int(slot.get("calls", 0))
            m["input_tokens"] += int(slot.get("input_tokens", 0))
            m["output_tokens"] += int(slot.get("output_tokens", 0))
            m["cost_usd"] = round(m["cost_usd"] + float(slot.get("cost_usd", 0.0)), 6)
            m["unpriced_calls"] += int(slot.get("unpriced_calls", 0))
            if slot.get("estimated_from_last_model"):
                m["estimated_from_last_model"] = True
            if slot.get("legacy_unattributed"):
                m["legacy_unattributed"] = True

    by_agent.sort(key=lambda r: r["cost_usd"], reverse=True)
    by_model_list = sorted(by_model.values(), key=lambda r: r["cost_usd"], reverse=True)
    return {"totals": totals, "by_agent": by_agent, "by_model": by_model_list,
            "by_locality": by_locality}


def reset():
    """Reset all counters (for testing)."""
    global _known
    with _lock:
        _usage.clear()
        _daily.clear()
        _daily_rows.clear()
        _daily_unmeasured.clear()
        _sessions.clear()
        _awaited.clear()
        _known = None
        _state["failed"] = False
        _state["reset"] = True
        _state["reset_stamp"] = _store_stamp()
        # Do not re-read the on-disk rollup after an explicit reset — an isolated test
        # that resets and then records must not inherit another run's spend.
        _state["loaded"] = True
