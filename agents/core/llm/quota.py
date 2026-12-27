"""H373 — see how much provider quota is left, and never hammer a provider that said stop.

Nerva learned about a provider's rate limit only from a failed request: a 429 benched the key in
one process's memory, and nothing showed how close the next one was. Hermes reads the quota
headers off every response and shares a 429 across processes; so does Nerva:

- **Captured on every response.** A response hook on every cloud backend's HTTP client
  (:func:`response_hook`, hung by ``llm_async_client``) reads the provider's own quota headers
  — OpenAI-style ``x-ratelimit-{limit,remaining,reset}-{requests,tokens}``, Anthropic's
  ``anthropic-ratelimit-{requests,tokens,input-tokens,output-tokens}-{limit,remaining,reset}``
  and ``retry-after`` — and stores the latest numbers per backend, key and model.
- **Shared across processes.** The numbers and every 429 live in one SQLite file under the
  data folder, so the hub, the CLI, the scheduler and any worker see the same state. A 429
  blocks that backend, key and model until its ``retry-after`` (else
  :data:`DEFAULT_BLOCK_SECONDS`, never more than :data:`MAX_BLOCK_SECONDS`): providers limit
  each model on its own, so the key's other models stay free, and a 429 on a request that
  names no model (:func:`request_model`) blocks the whole key. Every process's request hook
  (:func:`request_hook`) refuses a blocked request before it is sent
  (:class:`ProviderRateLimited`), so one 429 is not multiplied by retries elsewhere. Another
  key in the pool is not blocked: the Anthropic and Gemini backends fail over to it on a
  refusal, as they do on a 429.
- **Shown.** :func:`usage` gives each backend's requests/tokens left, their reset times and any
  block, for ``GET /api/llm/quota``, the HUD Provider Quota panel and ``/usage``.

Only cloud hosts are tracked (a local model has no quota), a key is identified by a short
fingerprint of its hash, never the key, and every failure here is swallowed: a quota reader
never breaks a request.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sqlite3
import threading
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from agents.core import owner_clock
from agents.core.persistence.shared_file import one_writer, use_wal

logger = logging.getLogger("jarvis.llm.quota")

DEFAULT_BLOCK_SECONDS = 30.0
MAX_BLOCK_SECONDS = 900.0
MAX_AFFINITY_ROWS = 4096         #: conversations whose key is remembered across a restart
KEY_HEADERS = ("x-api-key", "authorization", "x-goog-api-key", "api-key")
KINDS = ("requests", "tokens", "input-tokens", "output-tokens")

_DURATION_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
_MODEL_PATH_RE = re.compile(r"/models/([^/:]+):")


class ProviderRateLimited(httpx.RequestError):
    """A request to a backend and key that a provider rate-limited was refused before sending.

    Nothing was sent, so a caller with another key fails over to it (``retry_in`` is how long
    this key stays held, the least a key pool should cool it for)."""

    def __init__(self, message: str, *, request: httpx.Request | None = None, retry_in: float = 0.0) -> None:
        super().__init__(message, request=request)
        self.retry_in = retry_in


def key_fingerprint(request: httpx.Request) -> str:
    """A short fingerprint of the credential a request carries ("" when it carries none)."""
    for name in KEY_HEADERS:
        value = request.headers.get(name)
        if value:
            return hashlib.sha256(value.encode()).hexdigest()[:12]
    value = request.url.params.get("key")
    return hashlib.sha256(value.encode()).hexdigest()[:12] if value else ""


def request_model(request: httpx.Request) -> str:
    """The model a request asks for: Gemini names it in the path (``…/models/<model>:…``), the
    others in the JSON body's ``model``; ``""`` when neither does."""
    match = _MODEL_PATH_RE.search(request.url.path)
    if match:
        return match.group(1)
    try:
        body = json.loads(request.content)
    except Exception:          # no JSON body, or a streamed one that is not read here
        return ""
    model = body.get("model") if isinstance(body, dict) else None
    return model.removeprefix("models/") if isinstance(model, str) else ""


def parse_duration(text: str) -> float | None:
    """``"6m0s"``, ``"1.5s"``, ``"20ms"`` or a plain number of seconds, as seconds; ``None``
    when unreadable, which includes ``inf``, ``nan`` and a number too large for a float."""
    text = str(text or "").strip().lower()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        parts = _DURATION_RE.findall(text)
        if not parts or "".join(n + u for n, u in parts) != text:
            return None
        scale = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
        seconds = sum(float(n) * scale[u] for n, u in parts)
    return max(0.0, seconds) if math.isfinite(seconds) else None


def _reset_at(value: str, now: float) -> float | None:
    """A reset given as a duration (OpenAI) or an RFC 3339 time (Anthropic), as an epoch."""
    seconds = parse_duration(value)
    if seconds is not None:
        return now + seconds
    try:
        when = datetime.fromisoformat(str(value).strip())   # "Z" is read since 3.11
    except ValueError:
        return None
    return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()   # no zone: UTC, as retry-after


def retry_after(headers: Any, now: float | None = None) -> float | None:
    """Seconds from ``retry-after`` (a number or an HTTP date), ``None`` when absent or unreadable."""
    now = time.time() if now is None else now
    value = headers.get("retry-after") if headers is not None else None
    if not value or str(value).strip().startswith("-"):
        return None                  # a delay has no sign: a negative one leaves the default hold
    seconds = parse_duration(value)
    if seconds is not None:
        return seconds
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, when.timestamp() - now)


def _int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def parse_headers(headers: Any, now: float | None = None) -> dict:
    """The quota a response reports: ``{kind: {limit, remaining, reset_at}}``, plus
    ``retry_after``; empty when the response carries none."""
    now = time.time() if now is None else now
    out: dict = {}
    for kind in KINDS:
        entry = {}
        for field in ("limit", "remaining", "reset"):
            raw = headers.get(f"anthropic-ratelimit-{kind}-{field}") or headers.get(f"x-ratelimit-{field}-{kind}")
            if raw is None:
                continue
            if field == "reset":
                at = _reset_at(raw, now)
                if at is not None:
                    entry["reset_at"] = at
            else:
                number = _int(raw)
                if number is not None:
                    entry[field] = number
        if entry:
            out[kind] = entry
    wait = retry_after(headers, now)
    if wait is not None:
        out["retry_after"] = wait
    return out


class QuotaStore:
    """The shared quota state: the latest numbers per backend, key and model, and the 429 blocks
    (model ``""`` is a request that named none; a block on it covers the whole key)."""

    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            from agents.core.paths import data_path
            path = data_path("provider_quota.db")
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn, one_writer(conn):
            for table in ("quota", "blocks"):
                columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
                if columns and "model" not in columns:
                    conn.execute(f"DROP TABLE IF EXISTS {table}")   # kept per key only: minutes-old numbers and holds
            conn.execute("CREATE TABLE IF NOT EXISTS quota (backend TEXT NOT NULL, key_fp TEXT NOT NULL,"
                         " model TEXT NOT NULL, observed_at REAL NOT NULL, data TEXT NOT NULL,"
                         " PRIMARY KEY (backend, key_fp, model))")
            conn.execute("CREATE TABLE IF NOT EXISTS blocks (backend TEXT NOT NULL, key_fp TEXT NOT NULL,"
                         " model TEXT NOT NULL, until REAL NOT NULL, status INTEGER NOT NULL, at REAL NOT NULL,"
                         " PRIMARY KEY (backend, key_fp, model))")
            conn.execute("CREATE TABLE IF NOT EXISTS key_rests (provider TEXT NOT NULL, key_id TEXT NOT NULL,"
                         " until REAL NOT NULL, failures INTEGER NOT NULL, reason TEXT NOT NULL, status INTEGER,"
                         " PRIMARY KEY (provider, key_id))")
            conn.execute("CREATE TABLE IF NOT EXISTS key_affinity (provider TEXT NOT NULL, conversation TEXT NOT NULL,"
                         " key_id TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY (provider, conversation))")
            conn.execute("CREATE INDEX IF NOT EXISTS key_affinity_at ON key_affinity (at)")
            conn.execute("CREATE TABLE IF NOT EXISTS model_rests (provider TEXT NOT NULL, place TEXT NOT NULL,"
                         " model TEXT NOT NULL, until REAL NOT NULL, failures INTEGER NOT NULL, reason TEXT NOT NULL,"
                         " PRIMARY KEY (provider, place, model))")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=2.0, isolation_level=None)
        use_wal(conn, 2.0)
        return _Closing(conn)

    def record(self, backend: str, key_fp: str, data: dict, now: float | None = None, model: str = "") -> None:
        now = time.time() if now is None else now
        with self._lock, self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO quota (backend, key_fp, model, observed_at, data)"
                         " VALUES (?, ?, ?, ?, ?)", (backend, key_fp, model, now, json.dumps(data, sort_keys=True)))

    def block(self, backend: str, key_fp: str, seconds: float | None, status: int = 429,
              now: float | None = None, model: str = "") -> float:
        """Block ``model`` (``""``: every model) at ``backend``/``key_fp`` for ``seconds`` (the
        default when unknown); the end time."""
        now = time.time() if now is None else now
        wait = DEFAULT_BLOCK_SECONDS if seconds is None else seconds
        until = now + min(MAX_BLOCK_SECONDS, max(0.0, float(wait)))
        with self._lock, self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO blocks (backend, key_fp, model, until, status, at)"
                         " VALUES (?, ?, ?, ?, ?, ?)", (backend, key_fp, model, until, int(status), now))
        return until

    def blocked_until(self, backend: str, key_fp: str, now: float | None = None, model: str = "") -> float | None:
        """When the block on ``model`` ends: its own or the whole key's, whichever is later."""
        now = time.time() if now is None else now
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT MAX(until) FROM blocks WHERE backend=? AND key_fp=? AND model IN (?, '')",
                               (backend, key_fp, model)).fetchone()
        return row[0] if row and row[0] is not None and row[0] > now else None

    def held(self, backend: str, key_fps, now: float | None = None) -> float:
        """How many more seconds the longest hold on one of these keys lasts, on any model."""
        now = time.time() if now is None else now
        with self._lock, self._connect() as conn:
            ends = [conn.execute("SELECT MAX(until) FROM blocks WHERE backend=? AND key_fp=?",
                                 (backend, key_fp)).fetchone()[0] for key_fp in key_fps]
        return max(0.0, max((end for end in ends if end is not None), default=now) - now)

    def release(self, backend: str, key_fps) -> None:
        """End every hold on these keys at ``backend`` (the owner cleared the rest, H372)."""
        with self._lock, self._connect() as conn:
            conn.executemany("DELETE FROM blocks WHERE backend=? AND key_fp=?",
                             [(backend, key_fp) for key_fp in key_fps])

    # H372 — the rests of a key pool (``auth_rotation``), so that a restart or a re-detect does
    # not ask an exhausted account again at once. A key is named by its one-way ``key_id``.
    def save_rest(self, provider: str, key_id: str, *, until: float, failures: int, reason: str,
                  status: int | None) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO key_rests (provider, key_id, until, failures, reason, status)"
                         " VALUES (?, ?, ?, ?, ?, ?)", (provider, key_id, until, failures, reason, status))

    def load_rest(self, provider: str, key_id: str) -> tuple | None:
        with self._lock, self._connect() as conn:
            return conn.execute("SELECT until, failures, reason, status FROM key_rests"
                                " WHERE provider=? AND key_id=?", (provider, key_id)).fetchone()

    def clear_rest(self, provider: str, key_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM key_rests WHERE provider=? AND key_id=?", (provider, key_id))

    # H606 — the rests of the fallback lists (``model_rests``): a model that just failed is not
    # asked first by the next message. ``place`` is its host or local address.
    def rest_model(self, name: tuple, renew) -> tuple:
        """Store ``renew(the row held, or None)`` for ``name`` in one step, and return it."""
        with self._lock, self._connect() as conn, one_writer(conn):
            held = conn.execute("SELECT until, failures, reason FROM model_rests"
                                " WHERE provider=? AND place=? AND model=?", name).fetchone()
            row = renew(held)
            conn.execute("INSERT OR REPLACE INTO model_rests (provider, place, model, until, failures, reason)"
                         " VALUES (?, ?, ?, ?, ?, ?)", (*name, *row))
        return row

    def model_rests(self) -> dict[tuple, tuple]:
        with self._lock, self._connect() as conn:
            return {row[:3]: row[3:] for row in conn.execute(
                "SELECT provider, place, model, until, failures, reason FROM model_rests")}

    def end_model_rests(self, names=None) -> None:
        """Forget these rests, or every one (the owner wants the models asked again)."""
        with self._lock, self._connect() as conn:
            if names is None:
                conn.execute("DELETE FROM model_rests")
            else:
                conn.executemany("DELETE FROM model_rests WHERE provider=? AND place=? AND model=?", names)

    # H033 — the key each conversation is on, so that a restart does not move it to another
    # account and lose its prompt cache. The conversation is named by a one-way hash.
    def save_affinity(self, provider: str, conversation: str, key_id: str, now: float | None = None) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO key_affinity (provider, conversation, key_id, at)"
                         " VALUES (?, ?, ?, ?)", (provider, conversation, key_id, time.time() if now is None else now))
            conn.execute("DELETE FROM key_affinity WHERE at < (SELECT at FROM key_affinity"
                         " ORDER BY at DESC LIMIT 1 OFFSET ?)", (MAX_AFFINITY_ROWS - 1,))

    def load_affinity(self, provider: str, conversation: str) -> str | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT key_id FROM key_affinity WHERE provider=? AND conversation=?",
                               (provider, conversation)).fetchone()
        return row[0] if row else None

    def snapshot(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT backend, key_fp, model, observed_at, data FROM quota"
                                " ORDER BY backend, key_fp, model").fetchall()
            blocks = {(b, k, m): (u, s) for b, k, m, u, s in conn.execute(
                "SELECT backend, key_fp, model, until, status FROM blocks WHERE until > ?", (now,)).fetchall()}
        out = []
        seen = set()
        for backend, key_fp, model, observed_at, data in rows:
            seen.add((backend, key_fp, model))
            out.append(_entry(backend, key_fp, model, observed_at, _load(data), _held(blocks, backend, key_fp, model), now))
        for backend, key_fp, model in sorted(blocks):
            if (backend, key_fp, model) not in seen:
                out.append(_entry(backend, key_fp, model, None, {}, _held(blocks, backend, key_fp, model), now))
        return out


class _Closing:
    """``with`` closes the connection (sqlite3's own context manager only commits)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def __enter__(self) -> sqlite3.Connection:
        return self._conn

    def __exit__(self, *exc) -> None:
        self._conn.close()


def _load(text: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _held(blocks: dict, backend: str, key_fp: str, model: str) -> tuple | None:
    """A model's block: its own or the whole key's (model ``""``), whichever ends later."""
    held = [b for b in (blocks.get((backend, key_fp, model)), blocks.get((backend, key_fp, ""))) if b]
    return max(held) if held else None


def _entry(backend, key_fp, model, observed_at, data, block, now) -> dict:
    kinds = {}
    for kind in KINDS:
        entry = data.get(kind)
        if not isinstance(entry, dict):
            continue
        limit, remaining = entry.get("limit"), entry.get("remaining")
        fraction = (remaining / limit) if isinstance(limit, int) and limit > 0 and isinstance(remaining, int) else None
        reset_at = entry.get("reset_at")
        kinds[kind] = {"limit": limit, "remaining": remaining,
                       "left": None if fraction is None else round(max(0.0, min(1.0, fraction)), 4),
                       "resets_in": round(max(0.0, reset_at - now), 1)
                       if isinstance(reset_at, (int, float)) and math.isfinite(reset_at) else None}
    return {
        "backend": backend, "key": key_fp, "model": model, "observed_at": observed_at, "quota": kinds,
        "blocked": block is not None,
        "blocked_for": None if block is None else round(max(0.0, block[0] - now), 1),
        "block_status": None if block is None else block[1],
    }


_store: QuotaStore | None = None
_store_lock = threading.Lock()


def get_store() -> QuotaStore:
    global _store
    with _store_lock:
        if _store is None:
            _store = QuotaStore()
        return _store


def set_store(store: QuotaStore | None) -> None:
    global _store
    with _store_lock:
        _store = store


def _cloud(request: httpx.Request) -> bool:
    from agents.core.http_client import host_is_local

    return not host_is_local((request.url.host or "").lower().rstrip("."))


def _notice_hold(until: float) -> None:
    from ..turn_notices import record_turn_notice

    try:
        deadline = owner_clock.shown(math.ceil(until), "%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return
    record_turn_notice("provider.rate_limit", f"A provider limited a request. Nerva will hold matching "
                       f"requests until {deadline}. If you still need a reply, try again after that time.")


def request_hook(backend: str):
    """Refuse a request to a backend and key a provider rate-limited, before it is sent."""

    async def _hook(request: httpx.Request) -> None:
        from .key_pools import refuse_removed_key

        refuse_removed_key(backend, request)     # H372: a key the owner removed never leaves
        try:
            if not _cloud(request):
                return
            model = request_model(request)
            until = get_store().blocked_until(backend, key_fingerprint(request), model=model)
        except Exception:
            logger.debug("quota guard unavailable", exc_info=True)
            return
        if until is not None:
            _notice_hold(until)
            wait = max(0.0, until - time.time())
            named = f" ({model})" if model else ""
            raise ProviderRateLimited(f"{backend}{named} is rate-limited for {wait:.0f}s more (shared 429 guard)",
                                      request=request, retry_in=wait)

    return _hook


def response_hook(backend: str, *, own_pool: bool = False):
    """Record the quota a cloud response reports, and share a 429 with every process.
    *own_pool*: the adapter tells its key pool what became of each key itself; for every
    other client the hook does (H372)."""

    async def _hook(response: httpx.Response) -> None:
        try:
            from .key_pools import note_outcome, read_refusal

            await read_refusal(response)
            if not own_pool:
                note_outcome(backend, response)
        except Exception as exc:
            logger.warning("%s: the provider's answer could not be noted in its pool (type=%s)", backend,
                           type(exc).__name__)
        try:
            request = response.request
            if not _cloud(request):
                return
            key_fp, model = key_fingerprint(request), request_model(request)
            data = parse_headers(response.headers)
            store = get_store()
            if data:
                store.record(backend, key_fp, data, model=model)
            if response.status_code == 429:
                until = store.block(backend, key_fp, data.get("retry_after"), 429, model=model)
                _notice_hold(until)
                logger.warning("%s answered 429: every process holds %s on this key for %.0fs",
                               backend, model or "every model", until - time.time())
        except Exception:
            logger.debug("quota capture failed", exc_info=True)

    return _hook


def usage() -> list[dict]:
    """Every backend's quota and block, for the route, the panel and ``/usage``."""
    return get_store().snapshot()


def render(rows: list[dict]) -> str:
    """``/usage`` as text: one line per backend, model and key."""
    from ..owner_language import say

    if not rows:
        return say("No provider quota seen yet: it is read from each cloud provider's responses.",
                   "Încă nu se știe nicio cotă: se citește din răspunsurile fiecărui furnizor din cloud.")
    lines = []
    for row in rows:
        parts = []
        for kind, q in row["quota"].items():
            if q["remaining"] is None:
                continue
            left = f"{q['remaining']}" + (f"/{q['limit']}" if q["limit"] is not None else "")
            reset = say(f", resets in {q['resets_in']:.0f}s", f", se reface în {q['resets_in']:.0f}s") if q["resets_in"] is not None else ""
            parts.append(f"{kind} {left}{reset}")
        block = say(f" — BLOCKED for {row['blocked_for']:.0f}s after a {row['block_status']}",
                    f" — BLOCAT {row['blocked_for']:.0f}s după un {row['block_status']}") if row["blocked"] else ""
        key = say(f" (key {row['key'][:6]})", f" (cheia {row['key'][:6]})") if row["key"] else ""
        model = f" {row['model']}" if row.get("model") else ""
        lines.append(f"{row['backend']}{model}{key}: {', '.join(parts) or say('no quota headers', 'fără date de cotă')}{block}")
    return say("Provider quota:\n", "Cota la furnizori:\n") + "\n".join(lines)


__all__ = [
    "DEFAULT_BLOCK_SECONDS", "MAX_BLOCK_SECONDS", "ProviderRateLimited", "QuotaStore", "get_store",
    "key_fingerprint", "parse_duration", "parse_headers", "render", "request_hook", "request_model",
    "response_hook", "retry_after", "set_store", "usage",
]
