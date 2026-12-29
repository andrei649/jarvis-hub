#!/usr/bin/env python3
"""Collect and render evidence for the unattended 72-hour release soak (H23.24).

The collector is deliberately resilient: a failed endpoint, unreadable log, or
missing process metric is recorded in the sample instead of stopping the soak.

``python scripts/soak_report.py --start`` is the whole run in one command: it starts a
private hub with both Action Kernel switches on, samples and grades it, and stops that
hub and nothing else. Every run has its own folder under ``soak-out/``. A guard process stands
between the two and ends the hub when this program is gone, however it went.

Exit status: 0 the window was graded (with ``--fail-on-verdict``: PASS), 1 FAIL and 3
INCONCLUSIVE (both only with ``--fail-on-verdict``), 2 the run did not begin, 70 this program
failed and left no report, 130 the window was ended early.
"""

from __future__ import annotations

import argparse
import ctypes
import http.client
import ipaddress
import itertools
import json
import os
import queue
import re
import secrets
import signal
import socket
import statistics
import subprocess  # nosec B404 - this checkout's own hub, a fixed argv, never a shell
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
try:  # RB-2: NERVA_<X> is the preferred spelling of JARVIS_<X>; importing the core folds it in
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    import agents.core  # noqa: F401,E402
except Exception:  # noqa: BLE001  # nosec B110 - the script still runs on the JARVIS_ names
    pass
DEFAULT_DATA_DIR = REPO / "memory_logs"
DEFAULT_OUTPUT_DIR = REPO / "docs" / "research"
RUNS_DIR = REPO / "soak-out"  # --start: one folder per run, ignored by git
KERNEL_SWITCHES = ("JARVIS_ACTION_KERNEL", "JARVIS_UNIFIED_ACTION_API")
_START_SECONDS = 180
_STOP_SECONDS = 60  # a hub drains open requests and closes its stores before it ends
_LATE_SECONDS = 1  # a wait that ends later than this was not the scheduler: the machine was away
_ANSWER_SECONDS = 10  # a request that is not answered by then has failed
_CRASHED = 70  # apart from 1, which says that the window was measured and FAILED

_ENDPOINTS = {
    "health": "/healthz",
    "ready": "/readyz",
    "north_star": "/api/metrics/north-star",
    "kernel": "/api/metrics/kernel",
    "queue": "/autonomy/status",
    "audit": "/api/security/audit/verify",
    "resilience": "/api/resilience",
    "capabilities": "/api/metrics/capabilities",
}
_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$", re.IGNORECASE)
_PATH_RE = re.compile(r"(?:[A-Za-z]:\\|/)(?:[^\s:]+[/\\])+[^\s:]+")
_HEX_RE = re.compile(r"\b(?:0x)?[0-9a-f]{12,}\b", re.IGNORECASE)
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_ERROR_RE = re.compile(r"\b(?:error|exception|failed|failure|traceback|critical)\b", re.IGNORECASE)
_OPEN_QUEUE_STATES = {"proposed", "approved", "running", "blocked", "deferred"}

Fetch = Callable[[str], tuple[int | None, Any]]

# B105 matches the substring "pass" in the identifier; these are soak verdict
# labels printed in the report, not credentials.
PASS = "PASS"  # nosec B105
FAIL = "FAIL"
INCONCLUSIVE = "INCONCLUSIVE"

# The A2 bar, written down. These are the numbers the owner used to apply by eye when
# reading the rendered report; encoding them here is what turns the soak from a gate
# somebody has to sign into a check that reports its own verdict.
DEFAULT_THRESHOLDS: dict[str, float] = {
    "min_samples": 12,
    "max_missed_ratio": 0.01,  # share of the window that no sample covers
    "missed_samples_allowed": 2,  # and never less than this many, for a short window
    # Both hold for the time that was not covered and, on its own, for the number of samples.
    "min_availability": 0.99,  # share of samples where /healthz and /readyz were OK
    "max_restarts": 0,  # "unattended" means the process never came back up
    "max_audit_failures": 0,  # AUD-0: the audit chain verifies at every single sample
    "max_breach_samples": 0,  # any north-star guardrail breach sinks the window
    "max_breaker_samples": 0,  # no circuit breaker may sit open
    "max_rss_growth_ratio": 0.15,  # RSS may not grow more than 15% across the window
    "max_wal_bytes": 64 * 1024 * 1024,
}


def parse_duration(value: str) -> float:
    """Parse seconds or a compact s/m/h/d duration."""
    match = _DURATION_RE.fullmatch(value)
    if not match:
        raise ValueError(f"invalid duration: {value!r}")
    amount = float(match.group(1))
    multiplier = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2).lower()]
    return amount * multiplier


def _is_loopback(host: str | None) -> bool:
    try:
        return host == "localhost" or ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def http_fetcher(base_url: str, *, admin_token: str = "", timeout: float = _ANSWER_SECONDS) -> Fetch:
    """Return the real HTTP reader used by the CLI."""
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("base URL must use http:// or https://")
    base = base_url.rstrip("/")
    # A proxy from the environment cannot reach this machine's own hub, and would be sent its token.
    direct = [urllib.request.ProxyHandler({})] if _is_loopback(parsed.hostname) else []
    opener = urllib.request.build_opener(*direct)

    def fetch(path: str) -> tuple[int | None, Any]:
        headers = {"Accept": "application/json"}
        if admin_token:
            headers["X-Admin-Token"] = admin_token
        request = urllib.request.Request(f"{base}{path}", headers=headers)
        try:
            # Operator-selected endpoint; scheme was restricted to HTTP(S) above.
            with opener.open(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
                try:
                    return response.status, json.loads(raw)
                except json.JSONDecodeError:
                    return response.status, {"raw": raw[:1000]}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                payload: Any = json.loads(raw)
            except json.JSONDecodeError:
                payload = raw[:1000]
            return exc.code, payload
        except (OSError, http.client.HTTPException) as exc:
            return None, f"unreachable: {type(exc).__name__}: {exc}"

    return fetch


def process_memory(pid: int | None = None) -> dict:
    """Best-effort resident memory with no mandatory third-party dependency."""
    target = pid or os.getpid()
    try:
        import psutil  # type: ignore[import-not-found]

        return {
            "rss_bytes": int(psutil.Process(target).memory_info().rss),
            "source": f"pid:{target}",
        }
    except (ImportError, OSError):
        pass
    status = Path(f"/proc/{target}/status")
    if status.exists():
        match = re.search(r"^VmRSS:\s+(\d+)\s+kB", status.read_text(encoding="utf-8"), re.MULTILINE)
        if match:
            return {"rss_bytes": int(match.group(1)) * 1024, "source": f"pid:{target}"}
    return {"rss_bytes": None, "source": "unavailable"}


def sqlite_sizes(root: Path) -> dict:
    """Snapshot SQLite database, journal and WAL sizes below *root*."""
    files: dict[str, int] = {}
    if root.exists():
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            name = path.name.lower()
            if not (name.endswith((".db", ".sqlite", ".sqlite3", "-wal", "-shm", "-journal"))):
                continue
            try:
                files[str(path.relative_to(root))] = path.stat().st_size
            except OSError:
                continue
    return {
        "files": files,
        "total_bytes": sum(files.values()),
        "wal_bytes": sum(size for name, size in files.items() if name.lower().endswith("-wal")),
    }


def _signature(line: str) -> str:
    text = _PATH_RE.sub("<path>", line.strip())
    text = _HEX_RE.sub("<hex>", text)
    text = _NUMBER_RE.sub("<n>", text)
    return re.sub(r"\s+", " ", text)[:500]


def scan_error_lines(lines: list[str]) -> dict[str, int]:
    """Collapse error lines into redacted signatures (paths/ids/numbers removed)."""
    return dict(Counter(_signature(line) for line in lines if _ERROR_RE.search(line)))


def read_log_errors(path: Path | None, *, tail_bytes: int = 1_000_000) -> dict[str, int]:
    if path is None or not path.exists():
        return {}
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - tail_bytes))
            lines = stream.read().decode("utf-8", errors="replace").splitlines()
        return scan_error_lines(lines)
    except OSError:
        return {}


def _queue_evidence(payload: Any, at: str) -> dict:
    """Reduce the admin queue response to counts/age; never persist task content."""
    source = payload if isinstance(payload, dict) else {}
    stats = source.get("stats", {})
    stats = stats if isinstance(stats, dict) else {}
    clean_stats = {str(key): int(value) for key, value in stats.items() if isinstance(value, int)}
    pending = source.get("pending_decisions", [])
    pending_rows = pending if isinstance(pending, list) else []
    ages = []
    try:
        sampled_at = datetime.fromisoformat(at.replace("Z", "+00:00"))
        for row in pending_rows:
            created = row.get("created_at") if isinstance(row, dict) else None
            if not created:
                continue
            created_at = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
            ages.append(max(0.0, (sampled_at - created_at).total_seconds()))
    except (TypeError, ValueError):
        ages = []
    return {
        "stats": clean_stats,
        "depth": sum(value for key, value in clean_stats.items() if key in _OPEN_QUEUE_STATES),
        "pending_decisions": len(pending_rows),
        "oldest_pending_age_seconds": max(ages) if ages else None,
        "interrupt_budget_remaining": source.get("interrupt_budget_remaining"),
        "interrupt_budget_per_day": source.get("interrupt_budget_per_day"),
    }


def _capability_evidence(payload: Any) -> dict:
    """The counts and the names of what is missing. The full descriptions are 200 KB in every
    sample, 180 MB in a 72 hour window."""
    source = payload if isinstance(payload, dict) else {}
    rows = source.get("capabilities")
    return {
        **{key: value for key, value in source.items() if key != "capabilities"},
        "missing": sorted(str(row.get("id")) for row in rows if isinstance(row, dict) and row.get("state") == "missing")
        if isinstance(rows, list)
        else [],
    }


def collect_sample(
    fetch: Fetch,
    *,
    mem_reader: Callable[[], dict] = process_memory,
    db_reader: Callable[[], dict] | None = None,
    log_reader: Callable[[], dict[str, int]] | None = None,
    now_iso: str | None = None,
) -> dict:
    """Collect one sample; every individual failure is recorded, never raised."""
    now = datetime.fromtimestamp(time.time(), UTC).isoformat(timespec="milliseconds")
    sample: dict[str, Any] = {"at": now_iso or now}
    for key, path in _ENDPOINTS.items():
        try:
            status, payload = fetch(path)
            if status is None:
                sample[key] = {"status": None, "error": str(payload)}
            else:
                if key == "queue":
                    payload = _queue_evidence(payload, sample["at"])
                elif key == "capabilities":
                    payload = _capability_evidence(payload)
                sample[key] = {"status": status, "body": payload}
        except Exception as exc:  # collector boundary: evidence must continue
            sample[key] = {"status": None, "error": f"{type(exc).__name__}: {exc}"}
    for key, reader in (("memory", mem_reader), ("db", db_reader), ("log_errors", log_reader)):
        if reader is None:
            continue
        try:
            sample[key] = reader()
        except Exception as exc:  # collector boundary: evidence must continue
            sample[key] = {"error": f"{type(exc).__name__}: {exc}"}
    return sample


def _body(sample: dict, key: str) -> dict:
    value = sample.get(key, {})
    body = value.get("body", {}) if isinstance(value, dict) else {}
    return body if isinstance(body, dict) else {}


def _series(samples: list[dict], section: str, key: str) -> list[int | float]:
    values = []
    for sample in samples:
        value = sample.get(section, {})
        if isinstance(value, dict) and isinstance(value.get(key), (int, float)):
            values.append(value[key])
    return values


def _window(sample: dict) -> dict:
    value = sample.get("window")
    return value if isinstance(value, dict) else {}


def _seconds(sample: dict, key: str) -> float | None:
    value = _window(sample).get(key)
    return float(value) if isinstance(value, (int, float)) else None


def _taken_at(sample: dict) -> float:
    return datetime.fromisoformat(str(sample.get("at"))).timestamp()


def _elapsed(samples: list[dict]) -> float:
    """Seconds from the first sample to the end of the last one."""
    if not samples:
        return 0.0
    if (counted := _seconds(samples[-1], "elapsed_seconds")) is not None:
        return counted
    try:
        return max(0.0, _taken_at(samples[-1]) - _taken_at(samples[0]))
    except (TypeError, ValueError):
        return 0.0


def _between(earlier: dict, later: dict) -> float:
    """From one sample to the next, by the clock that moved more: the steady one stands still
    while Linux and macOS sleep, and the one on the wall can be set back."""
    wall = _taken_at(later) - _taken_at(earlier)
    begun = [elapsed - (_seconds(sample, "took_seconds") or 0) for sample in (earlier, later)
             if (elapsed := _seconds(sample, "elapsed_seconds")) is not None]
    return max(wall, begun[1] - begun[0]) if len(begun) == 2 else wall


def _coverage(samples: list[dict], interval: float | None) -> dict:
    """The longest time without a new sample, and how much of the window no sample covers.

    A sample covers one interval and the time that sampling usually takes: the median, and never
    more than its requests may take, so that freezes in most samples do not become the usual.
    Missed is what goes beyond that until the next sample, or what the collector itself noticed
    when that is more: a sample that took too long or was slept through, and a wait that ended
    late (``away_seconds``), which leaves no trace in a pause that is still on time. Nothing
    follows the last sample, so only its own time can tell. Two things stay unnoticed: an absence
    of less than ``_LATE_SECONDS``, and, where the steady clock runs on, freezes of less than those
    requests may take in more than half of the samples. They look like a slow hub, so the report
    says what sampling usually takes.
    """
    took = [value for sample in samples if (value := _seconds(sample, "took_seconds")) is not None]
    usual = min(statistics.median(took), len(_ENDPOINTS) * _ANSWER_SECONDS) if took else 0.0

    def frozen(sample: dict) -> float:
        late = (_seconds(sample, "took_seconds") or 0) - usual
        return (late if late > _LATE_SECONDS else 0) + (_seconds(sample, "asleep_seconds") or 0)

    try:
        pauses = [_between(a, b) for a, b in itertools.pairwise(samples)]
    except (TypeError, ValueError):
        return {"sampling_seconds": usual, "longest_pause_seconds": None, "missed_seconds": None}
    missed = sum(
        max(0.0, pause - (interval or pause) - usual, frozen(earlier) + (_seconds(later, "away_seconds") or 0))
        for pause, (earlier, later) in zip(pauses, itertools.pairwise(samples), strict=True)
    )
    last = samples[-1]
    missed += frozen(last)
    pauses.append((_seconds(last, "took_seconds") or 0) + (_seconds(last, "asleep_seconds") or 0))
    return {"sampling_seconds": usual, "longest_pause_seconds": max(pauses), "missed_seconds": missed}


def summarize(samples: list[dict], *, interval: float | None = None) -> dict:
    """Aggregate a possibly partial/malformed soak sample list."""
    if not samples:
        return {"samples": 0}
    uptimes = [
        _body(sample, "health").get("uptime_seconds")
        for sample in samples
        if isinstance(_body(sample, "health").get("uptime_seconds"), (int, float))
    ]
    restarts = sum(
        1 for previous, current in zip(uptimes, uptimes[1:], strict=False) if current < previous
    )
    rss = _series(samples, "memory", "rss_bytes")
    db_sizes = _series(samples, "db", "total_bytes")
    wal_sizes = _series(samples, "db", "wal_bytes")

    breaches: Counter[str] = Counter()
    breach_samples = 0
    audit_failures: list[str] = []
    breakers: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    switches_on = 0
    ungoverned: list[int] = []
    for sample in samples:
        kernel = _body(sample, "kernel")
        switches_on += kernel.get("enabled") is True and kernel.get("unified_action_api") is True
        if type(kernel.get("ungoverned_actions")) is int:
            ungoverned.append(kernel["ungoverned_actions"])

        north = _body(sample, "north_star")
        sample_breaches = north.get("guardrail_breaches", [])
        if isinstance(sample_breaches, dict):
            sample_breaches = [key for key, value in sample_breaches.items() if value]
        if isinstance(sample_breaches, list) and sample_breaches:
            breach_samples += 1
            breaches.update(str(item) for item in sample_breaches)

        audit_record = sample.get("audit", {})
        audit_status = audit_record.get("status") if isinstance(audit_record, dict) else None
        audit = _body(sample, "audit")
        audit_ok = audit.get("valid", audit.get("ok", True))
        if audit_status != 200 or (audit and audit_ok is not True):
            audit_failures.append(str(sample.get("at", "unknown")))

        for name, state in _body(sample, "resilience").get("circuit_breakers", {}).items():
            current = state.get("state") if isinstance(state, dict) else state
            if str(current).lower() not in ("closed", "ok", "none"):
                breakers[str(name)] += 1
        log_errors = sample.get("log_errors", {})
        if isinstance(log_errors, dict):
            errors.update(
                {
                    str(key): int(value)
                    for key, value in log_errors.items()
                    if isinstance(value, int)
                }
            )

    last = _window(samples[-1])
    return {
        **({"server": {"ended": last["hub_ended"]}} if "hub_ended" in last else {}),
        "samples": len(samples),
        "window": {
            "first": samples[0].get("at"),
            "last": samples[-1].get("at"),
            "interval_seconds": interval,
            "elapsed_seconds": _elapsed(samples),
            **_coverage(samples, interval),
        },
        "availability": {
            "health_ok": sum(
                1 for sample in samples if sample.get("health", {}).get("status") == 200
            ),
            "ready_ok": sum(
                1
                for sample in samples
                if sample.get("ready", {}).get("status") == 200
                and _body(sample, "ready").get("ready") is True
            ),
            "restarts_detected": restarts,
            "last_uptime_seconds": uptimes[-1] if uptimes else None,
        },
        "memory": {
            "first_rss": rss[0] if rss else None,
            "last_rss": rss[-1] if rss else None,
            "growth_bytes": rss[-1] - rss[0] if rss else None,
            "peak_rss": max(rss) if rss else None,
        },
        "database": {
            "first_bytes": db_sizes[0] if db_sizes else None,
            "last_bytes": db_sizes[-1] if db_sizes else None,
            "growth_bytes": db_sizes[-1] - db_sizes[0] if db_sizes else None,
            "wal_peak_bytes": max(wal_sizes) if wal_sizes else None,
        },
        "guardrails": {
            "samples_with_breaches": breach_samples,
            "breach_counts": dict(breaches),
        },
        "north_star": _body(samples[-1], "north_star"),
        "kernel": _body(samples[-1], "kernel"),
        "kernel_rail": {
            "samples_with_both_switches_on": switches_on,
            "samples_with_a_count": len(ungoverned),
            "most_ungoverned": max(ungoverned, default=None),
        },
        "queue": _body(samples[-1], "queue"),
        "audit": {"failures": audit_failures, "last": _body(samples[-1], "audit")},
        "circuit_breakers_non_closed": dict(breakers),
        "capabilities": _body(samples[-1], "capabilities"),
        "error_signatures": dict(errors),
    }


def evaluate(
    summary: dict,
    *,
    thresholds: dict[str, float] | None = None,
    complete: bool = True,
    require_kernel: bool = False,
) -> dict:
    """Grade a soak summary against the A2 bar.

    Returns ``PASS`` only when every check has evidence and every check clears.
    A check with no evidence (no RSS series because ``--pid`` was not supplied, say)
    is ``None`` and downgrades the window to ``INCONCLUSIVE`` — never to a quiet pass.

    ``require_kernel`` grades a window meant for making the Action Kernel the default
    (docs/decisions/2026-09-01-action-kernel-default-rail.md): both of its switches on at
    every sample, and no action that went around it.
    """
    limits = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    samples = int(summary.get("samples", 0) or 0)
    availability = summary.get("availability", {})
    memory = summary.get("memory", {})
    database = summary.get("database", {})
    guardrails = summary.get("guardrails", {})
    audit_failures = summary.get("audit", {}).get("failures", []) or []
    breakers = summary.get("circuit_breakers_non_closed", {}) or {}

    checks: list[dict[str, Any]] = []

    def add(check_id: str, ok: bool | None, detail: str) -> None:
        checks.append({"id": check_id, "ok": ok, "detail": detail})

    add(
        "samples",
        samples >= limits["min_samples"],
        f"{samples} samples (need ≥ {int(limits['min_samples'])})",
    )
    add(
        "window_complete",
        True if complete else None,
        "collector reached the requested duration"
        if complete
        else "window ended early — not enough evidence to grade",
    )

    if samples:
        for name, key in (("availability_health", "health_ok"), ("availability_ready", "ready_ok")):
            ok_count = int(availability.get(key, 0) or 0)
            ratio = ok_count / samples
            add(
                name,
                ratio >= limits["min_availability"],
                f"{ok_count}/{samples} OK ({ratio:.3%}, need ≥ {limits['min_availability']:.1%})",
            )
    else:
        add("availability_health", None, "no samples")
        add("availability_ready", None, "no samples")

    window = summary.get("window", {})
    pause, interval = window.get("longest_pause_seconds"), window.get("interval_seconds")
    if interval and pause is None:
        for name in ("no_gap", "samples_taken", "coverage"):
            add(name, None, "a sample does not say when it was taken")
    elif interval:
        elapsed, missed = window["elapsed_seconds"], window["missed_seconds"]
        step = interval + window["sampling_seconds"]
        most, share = limits["missed_samples_allowed"], limits["max_missed_ratio"]
        add(
            "no_gap",
            True if pause <= most * step else None,
            f"longest time without a new sample: {pause:,.1f} s (one every {interval:g} s, allowed "
            f"{most * step:,.1f} s); a machine that sleeps leaves a gap",
        )
        # A rule of its own: whatever hides a pause from the times cannot add a sample.
        due = int(elapsed // interval) + 1
        spare = int(max(share * due, most))
        add(
            "samples_taken",
            True if due - samples <= spare else None,
            f"{samples} of the {due} samples that one every {interval:g} s makes were taken "
            f"({spare} may be missing)",
        )
        allowed = max(share * elapsed, most * step)
        add(
            "coverage",
            True if missed <= allowed else None,
            f"{missed:,.1f} s of {elapsed:,.1f} s were not covered by a sample (allowed {allowed:,.1f} s; "
            f"sampling usually takes {window['sampling_seconds']:,.1f} s)",
        )

    if "server" in summary:
        ended = summary["server"].get("ended")
        add("server_alive", ended is None,
            "the hub was still running at the last sample" if ended is None
            else f"the hub ended by itself (exit status {ended}); see server.log")

    restarts = int(availability.get("restarts_detected", 0) or 0)
    add(
        "restarts",
        restarts <= limits["max_restarts"],
        f"{restarts} restart(s) detected (allowed {int(limits['max_restarts'])})",
    )
    add(
        "audit_chain",
        len(audit_failures) <= limits["max_audit_failures"],
        f"{len(audit_failures)} sample(s) failed audit verification (AUD-0 allows "
        f"{int(limits['max_audit_failures'])})",
    )
    breach_samples = int(guardrails.get("samples_with_breaches", 0) or 0)
    add(
        "guardrails",
        breach_samples <= limits["max_breach_samples"],
        f"{breach_samples} sample(s) reported a guardrail breach "
        f"(allowed {int(limits['max_breach_samples'])})",
    )
    open_breakers = sum(int(value) for value in breakers.values() if isinstance(value, int))
    add(
        "circuit_breakers",
        open_breakers <= limits["max_breaker_samples"],
        f"{open_breakers} non-closed breaker sample(s) across {sorted(breakers)}"
        if breakers
        else "no breaker left its closed state",
    )

    if require_kernel:
        rail = summary.get("kernel_rail", {})
        on, counted = (int(rail.get(key, 0) or 0) for key in
                       ("samples_with_both_switches_on", "samples_with_a_count"))
        add(
            "kernel_switches",
            samples > 0 and on == samples,
            f"JARVIS_ACTION_KERNEL and JARVIS_UNIFIED_ACTION_API were both on in {on}/{samples} samples",
        )
        most = rail.get("most_ungoverned")
        add(
            "ungoverned_actions",
            False if most else samples > 0 and counted == samples,
            f"at most {most} action(s) went around the kernel (allowed 0); "
            f"{counted}/{samples} samples carry the count",
        )

    first_rss, growth = memory.get("first_rss"), memory.get("growth_bytes")
    if (
        not isinstance(first_rss, (int, float))
        or not first_rss
        or not isinstance(growth, (int, float))
    ):
        add("memory_growth", None, "no RSS series (run with --pid to measure the server process)")
    else:
        ratio = growth / first_rss
        add(
            "memory_growth",
            ratio <= limits["max_rss_growth_ratio"],
            f"RSS grew {ratio:+.2%} ({int(growth):,} B, limit "
            f"{limits['max_rss_growth_ratio']:.0%})",
        )

    wal_peak = database.get("wal_peak_bytes")
    if not isinstance(wal_peak, (int, float)):
        add("wal_size", None, "no WAL series (check --data-dir)")
    else:
        add(
            "wal_size",
            wal_peak <= limits["max_wal_bytes"],
            f"WAL peaked at {int(wal_peak):,} B (limit {int(limits['max_wal_bytes']):,} B)",
        )

    failed = [check["id"] for check in checks if check["ok"] is False]
    unknown = [check["id"] for check in checks if check["ok"] is None]
    verdict = FAIL if failed else (INCONCLUSIVE if unknown else PASS)
    return {
        "verdict": verdict,
        "checks": checks,
        "failed": failed,
        "inconclusive": unknown,
        "thresholds": limits,
    }


_VERDICT_EXIT = {PASS: 0, FAIL: 1, INCONCLUSIVE: 3}
_VERDICT_MARK = {True: "✅", False: "❌", None: "❔"}


def _fmt_bytes(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "unavailable"
    return f"{int(value):,} B"


def render_report(
    summary: dict,
    *,
    generated_at: str,
    meta: dict,
    partial: bool = False,
    verdict: dict | None = None,
) -> str:
    """Render the human-readable evidence companion to the raw JSONL samples."""
    availability = summary.get("availability", {})
    memory = summary.get("memory", {})
    database = summary.get("database", {})
    guardrails = summary.get("guardrails", {})
    audit = summary.get("audit", {})
    window = summary.get("window", {})
    lines = [
        f"# Soak report — {generated_at[:10]}",
        "",
        "> **Partial window.** The requested soak did not reach its full duration."
        if partial
        else "> Complete collector window.",
        "",
        f"Generated: `{generated_at}` · samples: **{summary.get('samples', 0)}** · "
        f"interval: **{meta.get('interval')}s** · source: `{meta.get('base_url')}`"
        + (f" · revision: `{meta['revision']}`" if meta.get("revision") else ""),
        "",
        f"Requested: **{timedelta(seconds=meta.get('duration') or 0)}** · first sample: "
        f"`{window.get('first')}` · last sample: `{window.get('last')}` · "
        f"sampled for {timedelta(seconds=round(window.get('elapsed_seconds') or 0))}",
        "",
    ]
    if meta.get("write_errors"):
        lines += [f"Samples file: {meta['write_errors']}.", ""]
    if verdict is not None:
        lines += [
            f"## Verdict — **{verdict.get('verdict', INCONCLUSIVE)}**",
            "",
            "Graded automatically against the A2 thresholds; no owner sign-off step.",
            "",
            *[
                f"- {_VERDICT_MARK[check['ok']]} `{check['id']}` — {check['detail']}"
                for check in verdict.get("checks", [])
            ],
            "",
        ]
    lines += [
        "## Availability & restarts",
        "",
        f"- Health samples OK: **{availability.get('health_ok', 0)}/{summary.get('samples', 0)}**",
        f"- Ready samples OK: **{availability.get('ready_ok', 0)}/{summary.get('samples', 0)}**",
        f"- Restarts detected: **{availability.get('restarts_detected', 0)}**",
        f"- Last uptime: **{availability.get('last_uptime_seconds')} seconds**",
        "",
        "## Process memory",
        "",
        f"- First / last RSS: {_fmt_bytes(memory.get('first_rss'))} / {_fmt_bytes(memory.get('last_rss'))}",
        f"- Growth / peak: {_fmt_bytes(memory.get('growth_bytes'))} / {_fmt_bytes(memory.get('peak_rss'))}",
        "",
        "## SQLite & WAL",
        "",
        f"- Database growth: {_fmt_bytes(database.get('growth_bytes'))}",
        f"- WAL peak: {_fmt_bytes(database.get('wal_peak_bytes'))}",
        "",
        "## Guardrails",
        "",
        f"- Samples with breaches: **{guardrails.get('samples_with_breaches', 0)}**",
        f"- Breach counts: `{json.dumps(guardrails.get('breach_counts', {}), sort_keys=True)}`",
        "",
        "## North-star",
        "",
        f"```json\n{json.dumps(summary.get('north_star', {}), indent=2, ensure_ascii=False)}\n```",
        "",
        "## Queue & kernel",
        "",
        f"```json\n{json.dumps({'queue': summary.get('queue', {}), 'kernel': summary.get('kernel', {})}, indent=2, ensure_ascii=False)}\n```",
        "",
        "## Audit-chain",
        "",
        f"- Failed verification samples: `{json.dumps(audit.get('failures', []))}`",
        "",
        "## Circuit breakers & plugin capability failures",
        "",
        f"- Non-closed breaker samples: `{json.dumps(summary.get('circuit_breakers_non_closed', {}), sort_keys=True)}`",
        f"- Latest capability snapshot: `{json.dumps(summary.get('capabilities', {}), sort_keys=True)}`",
        "",
        "## Error signatures",
        "",
        "Only redacted, collapsed signatures are retained; raw log lines and paths are not copied.",
        "",
    ]
    signatures = summary.get("error_signatures", {})
    lines.extend(
        [f"- **{count}×** `{signature}`" for signature, count in sorted(signatures.items())]
        or ["- None observed."]
    )
    return "\n".join(lines) + "\n"


class SampleFile:
    """The samples as JSON lines on disk. One that cannot be written now, because another program
    holds the file or the disk is full, stays in memory and is written with the next."""

    def __init__(self, path: Path) -> None:
        self.path, self.unsaved, self.size, self.errors, self.last_error = path, [], 0, 0, ""

    def add(self, sample: dict) -> None:
        self.unsaved.append(sample)
        self.save()

    def save(self) -> None:
        if not self.unsaved:
            return
        data = "".join(json.dumps(sample, ensure_ascii=False) + "\n" for sample in self.unsaved).encode()
        try:
            self.path.touch()
            with self.path.open("r+b") as stream:
                stream.seek(self.size)  # over what a write that broke off left behind
                stream.write(data)
                stream.truncate()
                stream.flush()
                os.fsync(stream.fileno())
        except OSError as exc:
            self.errors += 1
            self.last_error = f"{type(exc).__name__}: {exc}"
            print(f"A sample could not be saved ({self.last_error}); it is kept and written later.", file=sys.stderr)
            return
        self.size, self.unsaved = self.size + len(data), []

    def problems(self) -> str:
        if not self.errors:
            return ""
        return (f"{self.errors} write(s) failed, {len(self.unsaved)} sample(s) are only in this report "
                f"(last: {self.last_error})")


def load_samples(path: Path) -> list[dict]:
    """Load durable JSONL, ignoring torn lines from an interrupted final write."""
    samples = []
    if not path.exists():
        return samples
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            samples.append(value)
    return samples


class SoakError(RuntimeError):
    """The run did not begin; nothing was measured."""


def run_folder(parent: Path, started: datetime) -> Path:
    """A folder of its own for this run, also when another one begins in the same second."""
    parent.mkdir(parents=True, exist_ok=True)
    stem, number = f"{started:%Y%m%dT%H%M%SZ}", 1
    folder = parent / stem
    while True:
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            number += 1
            folder = parent / f"{stem}-{number}"


def hub_command() -> list[str]:
    return [sys.executable, "-s", str(REPO / "serve.py")]


def checkout_revision() -> str:
    """The commit this checkout is on, ending in ``-dirty`` when a tracked file differs from it."""
    try:
        found = subprocess.run(  # noqa: S603  # nosec B603, B607 - fixed argv, no shell
            ["git", "describe", "--always", "--dirty", "--abbrev=40", "--exclude=*"],  # noqa: S607
            cwd=REPO, capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return found.stdout.strip() or "unknown"


def _port_taken(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
    except OSError:
        return False
    return True


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _data_folder(folder: Path) -> Path:
    return folder / "hub-profiles" / "soak"


def _hub_number(folder: Path) -> int:
    """The process that said it is this run's hub: the first thing it writes, before it listens."""
    from agents.core.install_identity import HUB_LOCK_FILE

    return int((_data_folder(folder) / HUB_LOCK_FILE).read_text(encoding="ascii"))


def _descendants(pid: int) -> list[Any]:
    """Handles that stay with these very processes, also when a number is used again."""
    with suppress(ImportError):
        import psutil

        with suppress(psutil.Error):
            return psutil.Process(pid).children(recursive=True)
    return []


def _kill(processes: list[Any]) -> None:
    for process in processes:
        with suppress(Exception):  # it ended meanwhile, or belongs to someone else by now
            process.kill()


def _dies_with_the_guard() -> Callable[[], None] | None:
    """Linux: the kernel ends the hub when the guard itself is killed outright."""
    if not sys.platform.startswith("linux"):
        return None
    prctl = ctypes.CDLL(None).prctl

    def ask() -> None:
        prctl(1, int(signal.SIGKILL))  # PR_SET_PDEATHSIG

    return ask


def guard(folder: Path, stop_seconds: float, command: list[str]) -> int:
    """Run *command*, this run's hub, until it ends or the collector is gone.

    Standard input is a pipe that only the collector can write to. A byte in it asks for the
    end, ``k`` for the end at once, and the system closes it when the collector ends in any way
    at all, also killed. The exit status is the hub's own.
    """
    news: queue.SimpleQueue[object] = queue.SimpleQueue()  # safe to fill from a signal handler
    for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: news.put(b"s"))
    (folder / "guard.pid").write_text(str(os.getpid()), encoding="ascii")
    own: dict[str, Any] = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True, "preexec_fn": _dies_with_the_guard()}  # noqa: PLW1509 - no thread runs yet
    )
    hub = subprocess.Popen(command, stdin=subprocess.DEVNULL, **own)  # noqa: S603  # nosec B603 - fixed argv, no shell

    def listen() -> None:
        while word := os.read(0, 1):
            news.put(word)
        news.put(b"")

    def watch() -> None:
        hub.wait()
        news.put(None)

    for work in (listen, watch):
        threading.Thread(target=work, daemon=True).start()
    word = news.get()
    family = _descendants(hub.pid)
    if word is not None and word != b"k":
        deadline = time.monotonic() + stop_seconds
        with suppress(OSError):
            if os.name == "nt":
                hub.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.kill(_asked(folder, hub.pid), signal.SIGTERM)
        while hub.poll() is None and (left := deadline - time.monotonic()) > 0:
            with suppress(queue.Empty):
                if news.get(timeout=left) == b"k":
                    break
    if hub.poll() is None:
        family += _descendants(hub.pid)
        if os.name == "nt":
            subprocess.run(  # noqa: S603, S607  # nosec B603, B607
                ["taskkill", "/PID", str(hub.pid), "/T", "/F"],
                check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
    if os.name != "nt":
        with suppress(OSError):
            os.killpg(hub.pid, signal.SIGKILL)  # what the hub left behind in its own group
    _kill(family)
    status = hub.wait()
    if status >= 2**31:  # a Windows status such as an access violation
        return status - 2**32
    return status if status >= 0 else 128 - status


def _asked(folder: Path, started: int) -> int:
    """Whom to ask: the hub itself when a launcher stands in front of it."""
    with suppress(OSError, ValueError):
        pid = _hub_number(folder)
        if os.getpgid(pid) == started:
            return pid
    return started


class PrivateHub:
    """This checkout's hub, started for one run: an empty profile, a token and a port of its own.

    Only this hub is ever stopped, by the guard that started it. It is never looked up by a port
    or a name, so the installed hub can keep running beside it.
    """

    def __init__(self, folder: Path, *, port: int | None, kernel: bool) -> None:
        from scripts.start_profile import profile_environment

        if port and _port_taken(port):
            raise SoakError(f"something already answers on port {port}; leave out --port to use a free one")
        self.port = port or _free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.token = secrets.token_urlsafe(32)
        self.log = folder / "server.log"
        self.folder = folder
        self.data = _data_folder(folder)
        self.data.mkdir(parents=True)
        self.pid: int | None = None
        self.serving: Any = None
        self.revision = checkout_revision()
        env = profile_environment(self.data)
        # Without a folder for its keys the hub signs with, or creates, the installed hub's.
        env.update(JARVIS_PORT=str(self.port), JARVIS_ADMIN_TOKEN=self.token, JARVIS_KEY_DIR=str(folder / "hub-keys"))
        if "RUNNER_TRACKING_ID" in os.environ:  # how a GitHub runner finds what a cancelled job left
            env["RUNNER_TRACKING_ID"] = os.environ["RUNNER_TRACKING_ID"]
        if kernel:
            env.update(dict.fromkeys(KERNEL_SWITCHES, "1"))
        # A group of its own keeps Ctrl+C away from the guard. On Windows a console that closes ends
        # everything attached to it, so the guard and the hub have one of their own, without a window.
        apart: dict[str, Any] = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
            if os.name == "nt"
            else {"start_new_session": True}
        )
        command = [sys.executable, "-s", str(Path(__file__).resolve()), "--guard", str(folder), str(_STOP_SECONDS)]
        with self.log.open("wb") as log:
            self.process = subprocess.Popen(  # noqa: S603  # nosec B603 - fixed argv, no shell
                [*command, *hub_command()], cwd=REPO, env=env, stdin=subprocess.PIPE, stdout=log,
                stderr=subprocess.STDOUT, bufsize=0, **apart
            )

    def wait_until_ready(self) -> None:
        fetch = http_fetcher(self.base_url, admin_token=self.token)
        deadline = time.monotonic() + _START_SECONDS
        while fetch("/readyz")[0] != 200:
            if (status := self.process.poll()) is not None:
                raise SoakError(f"the hub ended while it was starting (exit status {status})")
            if time.monotonic() > deadline:
                raise SoakError(f"the hub was not ready within {_START_SECONDS} seconds")
            time.sleep(0.5)
        self.pid = self._serving_process()

    def _serving_process(self) -> int:
        """The process that holds the port. In a Windows virtual environment the one started here
        is a launcher that waits for the real interpreter, and its memory never moves."""
        try:
            pid = _hub_number(self.folder)
        except (OSError, ValueError) as exc:
            raise SoakError(f"the hub did not say which process it is ({type(exc).__name__})") from exc
        with suppress(ImportError):
            import psutil

            try:
                self.serving = psutil.Process(pid)
                held = self.serving.net_connections("tcp")
            except psutil.Error:
                return pid  # this system does not tell; the hub's own word stands
            if not any(row.status == psutil.CONN_LISTEN and row.laddr.port == self.port for row in held):
                raise SoakError(f"process {pid} is not the one that listens on port {self.port}")
        return pid

    def wait(self, seconds: float) -> int | None:
        """Up to *seconds* for the hub to end by itself: its exit status, or None while it runs.
        In steps of a second, because Windows hands a signal over only between two waits."""
        deadline = time.monotonic() + seconds
        while (status := self.process.poll()) is None and (left := deadline - time.monotonic()) > 0:
            time.sleep(min(1, left))
        return status

    def _tell(self, word: bytes) -> None:
        with suppress(OSError, ValueError):  # the guard is already gone
            os.write(self.process.stdin.fileno(), word)

    def hurry(self) -> None:
        """End the hub without waiting for it to finish. Safe in a signal handler."""
        self._tell(b"k")

    def stop(self) -> None:
        """Have the guard ask the hub to end, and end it after a minute."""
        self._tell(b"s")
        if self.wait(_STOP_SECONDS + 15) is None:
            self.process.kill()
            self.process.wait()
        # Normally nothing is left. A guard that was killed could not do this.
        if self.serving is not None and self.serving.is_running():
            _kill([*_descendants(self.serving.pid), self.serving])
        self.process.stdin.close()

    def last_lines(self, count: int = 30) -> str:
        return "\n".join(self.log.read_text(encoding="utf-8", errors="replace").splitlines()[-count:])


def stop_recorded(folders: list[Path]) -> int:
    """End what a run that is gone left behind: only a process whose number is in the run's own
    folder and whose environment names that folder, so a number used again is left alone."""
    for folder in (path.resolve() for path in folders if path.is_dir()):
        import psutil

        for number in (lambda at=folder: int((at / "guard.pid").read_text(encoding="ascii")),
                       lambda at=folder: _hub_number(at)):
            try:
                process = psutil.Process(number())
                if process.environ().get("JARVIS_HOME") != str(folder / "hub"):
                    continue
            except (OSError, ValueError, psutil.Error):
                continue
            family = _descendants(process.pid)
            print(f"stopping process {process.pid} of {folder}", flush=True)
            with suppress(psutil.Error):
                process.terminate()
            psutil.wait_procs([process], timeout=_STOP_SECONDS + 15)
            _kill([process, *family])
    return 0


class _Stops:
    """Ctrl+C, a terminal that closes and a service that stops this program, as one thing.

    The first ends the window and the report is still written; more of them change nothing until
    it is. One that comes while the hub is ending makes that quick. A signal that was ignored
    when this program started stays so: ``nohup`` asks for that. When a console closes, Windows
    ends the program at once: the samples stay, the guard ends the hub, ``--grade`` writes the
    report.
    """

    def __enter__(self) -> _Stops:
        self.act: Callable[[], object] = self._interrupt
        self.before = {}
        for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
            number = getattr(signal, name, None)
            if number is not None and signal.getsignal(number) is not signal.SIG_IGN:
                self.before[number] = signal.signal(number, lambda *_: self.act()) or signal.SIG_DFL
        return self

    def __exit__(self, *_exc: object) -> None:
        self.hold()
        for number, handler in self.before.items():
            signal.signal(number, handler)

    def _interrupt(self) -> None:
        self.hold()
        raise KeyboardInterrupt

    def hold(self) -> None:
        self.act = lambda: None


@contextmanager
def _machine_awake() -> Iterator[None]:
    """Windows and macOS sleep when nobody types, and a window that was slept through proves
    nothing. Best effort: the checks of the window tell when it did not work."""
    from agents.core.power import KeepAwake

    hold = KeepAwake(enabled=lambda: True)
    hold.acquire(lambda: None)  # the person who typed the command asked for the window
    try:
        yield
    finally:
        hold.release_all()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog="With --start alone this is the 72 hour soak that the Action Kernel decision needs. "
        "Without it the collector samples a hub that already runs.",
    )
    parser.add_argument(
        "--start",
        action="store_true",
        help="Start a private hub for this run, with JARVIS_ACTION_KERNEL and "
        "JARVIS_UNIFIED_ACTION_API on, grade it as with --require-kernel, and stop it at the end.",
    )
    parser.add_argument(
        "--as-shipped",
        action="store_true",
        help="With --start: leave both kernel switches as they ship and do not grade them.",
    )
    parser.add_argument(
        "--grade", type=Path, metavar="SAMPLES",
        help="Grade a saved samples file and write its report and verdict beside it: for a run that "
        "ended before it could.",
    )
    parser.add_argument(
        "--stop", type=Path, nargs="+", metavar="RUN_FOLDER",
        help="End the private hub that a run recorded in its folder, if it still runs.",
    )
    parser.add_argument("--port", type=int, help="With --start: this loopback port instead of a free one.")
    parser.add_argument("--base-url", help="The running hub to sample (default http://127.0.0.1:8080).")
    parser.add_argument("--duration", default="72h")
    parser.add_argument("--interval", default="5m")
    parser.add_argument("--admin-token", help="Default: JARVIS_ADMIN_TOKEN from the environment.")
    parser.add_argument(
        "--pid",
        type=int,
        help="Jarvis server PID used for process-RSS evidence. Omitted: the leak check "
        "reports INCONCLUSIVE rather than measuring the collector's own process.",
    )
    parser.add_argument("--data-dir", type=Path, help=f"The hub's data folder (default {DEFAULT_DATA_DIR}).")
    parser.add_argument("--log", type=Path)
    parser.add_argument(
        "--output-dir",
        type=Path,
        help=f"Default {DEFAULT_OUTPUT_DIR}; with --start a new folder for each run under {RUNS_DIR}.",
    )
    parser.add_argument(
        "--fail-on-verdict",
        action="store_true",
        help=f"Exit {_VERDICT_EXIT[FAIL]} on {FAIL} and {_VERDICT_EXIT[INCONCLUSIVE]} on "
        f"{INCONCLUSIVE}, so an unattended runner can gate on the soak. A crash exits {_CRASHED}.",
    )
    parser.add_argument(
        "--require-kernel",
        action="store_true",
        help="Fail unless every sample reports JARVIS_ACTION_KERNEL and JARVIS_UNIFIED_ACTION_API "
        "on and no ungoverned action: the soak that the default flip needs.",
    )
    return parser


def run_paths(output_dir: Path, started: datetime) -> tuple[Path, Path, Path]:
    """This run's own samples, report and verdict. The day names them; a later run on the
    same day adds its time, so no window counts, or replaces, another run's evidence."""
    for stem in (f"{started:%Y-%m-%d}", f"{started:%Y-%m-%dT%H%M%S}", f"{started:%Y-%m-%dT%H%M%S.%f}"):
        paths = tuple(output_dir / f"{stem}-soak-{name}" for name in
                      ("samples.jsonl", "report.md", "verdict.json"))
        if not any(path.exists() for path in paths):
            break
    return paths


def grade_paths(samples: Path, folder: Path) -> tuple[Path, Path]:
    """Where the report and the verdict of saved samples go; never over ones that exist."""
    stem = samples.name.removesuffix(".jsonl").removesuffix("-soak-samples")
    for number in itertools.count(1):
        named = stem if number == 1 else f"{stem}-{number}"
        paths = folder / f"{named}-soak-report.md", folder / f"{named}-soak-verdict.json"
        if not any(path.exists() for path in paths):
            break
    return paths


def _write(path: Path, text: str) -> None:
    """A virus scanner or a sync program on Windows can hold a new file for a moment."""
    for left in range(4, -1, -1):
        try:
            path.write_text(text, encoding="utf-8", newline="\n")
            return
        except OSError:
            if not left:
                raise
            time.sleep(0.5)


def write_evidence(
    samples: list[dict], run: dict, sample_path: Path, report_path: Path, verdict_path: Path,
    *, write_errors: str = "",
) -> dict | None:
    """Grade *samples* as *run* asked, then write and print it. None when it could not be written."""
    duration, interval = run["requested_seconds"], run["interval_seconds"]
    summary = summarize(samples, interval=interval)
    partial = _elapsed(samples) < duration
    generated_at = datetime.now(UTC).isoformat(timespec="seconds")
    verdict = evaluate(summary, complete=not partial, require_kernel=run["require_kernel"])
    report = render_report(
        summary,
        generated_at=generated_at,
        meta={"interval": interval, "duration": duration, "base_url": run.get("base_url"),
              "revision": run.get("revision"), "write_errors": write_errors},
        partial=partial,
        verdict=verdict,
    )
    window = {"requested_seconds": duration, "interval_seconds": interval, "complete": not partial}
    measured = summary.get("window", {})
    window |= {"elapsed_seconds": measured.get("elapsed_seconds", 0.0),
               "first_sample": measured.get("first"), "last_sample": measured.get("last")}
    if run.get("revision"):
        window["revision"] = run["revision"]
    record = {"generated_at": generated_at, "samples": summary.get("samples", 0), **window, **verdict}
    lost = None
    try:
        _write(report_path, report)
        _write(verdict_path, json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    except OSError as exc:
        lost = exc
    print(f"samples: {sample_path}")
    if not lost:
        print(f"report:  {report_path}")
    print(f"verdict: {verdict_path if not lost else 'not saved'} -> {verdict['verdict']}")
    for check in verdict["checks"]:
        print(f"  {_VERDICT_MARK[check['ok']]} {check['id']}: {check['detail']}")
    if lost:
        print(f"The report could not be written ({type(lost).__name__}: {lost}). When that is solved:\n"
              f"  python scripts/soak_report.py --grade {sample_path}", file=sys.stderr)
        return None
    return verdict


def _status(verdict: dict | None, args: argparse.Namespace) -> int:
    if verdict is None:
        return _CRASHED
    return _VERDICT_EXIT[verdict["verdict"]] if args.fail_on_verdict else 0


def _pause(seconds: float, hub: PrivateHub | None) -> float:
    """Wait, in short steps, or until the hub ends. Returns the seconds this machine was away
    meanwhile: asleep, or this program held."""
    deadline, away = time.monotonic() + seconds, 0.0
    while (left := deadline - time.monotonic()) > 0 and (hub is None or hub.wait(0) is None):
        step, wall, steady = min(1, left), time.time(), time.monotonic()
        time.sleep(step)
        late = max(time.time() - wall, time.monotonic() - steady) - step  # one of them stops in a sleep
        away += late if late > _LATE_SECONDS else 0
    return away


def run_window(args: argparse.Namespace, folder: Path, stops: _Stops, hub: PrivateHub | None = None) -> int:
    """Sample *args.base_url* for the window, then write and print the graded evidence."""
    duration, interval = args.duration, args.interval
    paths = run_paths(folder, datetime.now(UTC))
    fetch = http_fetcher(args.base_url, admin_token=args.admin_token)
    kept = SampleFile(paths[0])
    # In the first sample, so that the file alone is enough to grade the window.
    run = {"requested_seconds": duration, "interval_seconds": interval, "require_kernel": args.require_kernel,
           "base_url": args.base_url, **({"revision": hub.revision} if hub else {})}
    first: dict[str, Any] = {"run": run}
    away = 0.0
    interrupted = False
    started = time.monotonic()
    try:
        while True:
            begun, wall = time.monotonic(), time.time()
            sample = collect_sample(
                fetch,
                mem_reader=(
                    (lambda: process_memory(args.pid))
                    if args.pid
                    else (lambda: {"rss_bytes": None, "source": "not_configured"})
                ),
                db_reader=lambda: sqlite_sizes(args.data_dir),
                log_reader=lambda: read_log_errors(args.log),
            )
            ended = hub.wait(0) if hub else None  # its exit status when it is gone before we stopped it
            now = time.monotonic()
            elapsed, took = now - started, now - begun
            asleep = time.time() - wall - took  # the steady clock stood still meanwhile
            sample["window"] = {"elapsed_seconds": elapsed, "took_seconds": took,
                                "asleep_seconds": asleep if asleep > _LATE_SECONDS else 0.0,
                                "away_seconds": away, **({"hub_ended": ended} if hub else {})}
            kept.add({**sample, **first})
            first = {}
            if elapsed >= duration or ended is not None:
                break
            # The next multiple of the interval, whatever sampling took. The twentieth keeps a wait
            # that ended a moment early from sampling the same moment twice.
            due = (int(elapsed / interval + 0.05) + 1) * interval
            away = _pause(min(due, duration) - elapsed, hub)
        stops.hold()
    except KeyboardInterrupt:
        interrupted = True
    kept.save()
    samples = [*load_samples(kept.path), *kept.unsaved]
    verdict = write_evidence(samples, run, *paths, write_errors=kept.problems())
    if interrupted and verdict:
        return 130
    return _status(verdict, args)


def soak_a_private_hub(args: argparse.Namespace, stops: _Stops) -> int:
    folder = run_folder((args.output_dir or RUNS_DIR).resolve(), datetime.now(UTC))
    print(f"run:     {folder}", flush=True)
    args.require_kernel = not args.as_shipped
    hub = None
    with _machine_awake():
        try:
            hub = PrivateHub(folder, port=args.port, kernel=args.require_kernel)
            hub.wait_until_ready()
            print(f"hub:     {hub.base_url} (process {hub.pid}); Ctrl+C ends the window early", flush=True)
            args.base_url, args.admin_token, args.pid = hub.base_url, hub.token, hub.pid
            args.data_dir, args.log = hub.data, hub.log
            return run_window(args, folder, stops, hub)
        except SoakError as exc:
            print(f"The soak did not begin: {exc}.", file=sys.stderr)
            if hub:
                print(f"{hub.last_lines()}\nThe whole log: {hub.log}", file=sys.stderr)
            return 2
        finally:
            stops.hold()
            if hub:
                stops.act = hub.hurry
                hub.stop()
                stops.hold()


def grade_saved(args: argparse.Namespace) -> int:
    """Grade a samples file as its run asked for; a file without that record, as the options say."""
    samples = load_samples(args.grade)
    asked = samples[0].get("run") if samples else None
    run = {"requested_seconds": args.duration, "interval_seconds": args.interval, "require_kernel": False,
           "base_url": args.base_url, **(asked if isinstance(asked, dict) else {})}
    run["require_kernel"] = bool(run["require_kernel"] or args.require_kernel)
    folder = args.output_dir or args.grade.parent
    folder.mkdir(parents=True, exist_ok=True)
    return _status(write_evidence(samples, run, args.grade, *grade_paths(args.grade, folder)), args)


def main(argv: list[str]) -> int:
    if argv[:1] == ["--guard"]:  # started by PrivateHub, never by a person
        return guard(Path(argv[1]), float(argv[2]), argv[3:])
    for stream in (sys.stdout, sys.stderr):  # a Windows code page has no check mark
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.duration, args.interval = parse_duration(args.duration), parse_duration(args.interval)
    except ValueError as exc:
        parser.error(str(exc))
    if args.interval <= 0 or args.duration <= 0:
        parser.error("duration and interval must be positive")
    theirs = [f"--{name.replace('_', '-')}" for name in ("base_url", "pid", "data_dir", "log", "admin_token")
              if getattr(args, name) is not None]
    if sum(map(bool, (args.start, args.grade, args.stop))) > 1:
        parser.error("--start, --grade and --stop are three different things; choose one")
    if args.start and theirs:
        parser.error(f"--start runs a hub of its own; leave out {', '.join(theirs)}")
    if args.as_shipped and args.require_kernel:
        parser.error("--as-shipped leaves out what --require-kernel asks for")
    if not args.start and (args.as_shipped or args.port is not None):
        parser.error("--as-shipped and --port belong to --start")
    if args.grade and not args.grade.is_file():
        parser.error(f"--grade: there is no file {args.grade}")
    if args.stop:
        return stop_recorded(args.stop)
    try:
        with _Stops() as stops:
            if args.grade:
                return grade_saved(args)
            if args.start:
                return soak_a_private_hub(args, stops)
            args.base_url = args.base_url or "http://127.0.0.1:8080"
            if args.admin_token is None:
                args.admin_token = os.environ.get("JARVIS_ADMIN_TOKEN", "")
            args.data_dir = args.data_dir or DEFAULT_DATA_DIR
            folder = args.output_dir or DEFAULT_OUTPUT_DIR
            folder.mkdir(parents=True, exist_ok=True)
            return run_window(args, folder, stops)
    except KeyboardInterrupt:
        print("Stopped before a report was written.", file=sys.stderr)
        return 130
    except Exception:  # its own status: 1 would read as a window that was measured and failed
        traceback.print_exc()
        print("This program failed. Samples it saved can be graded with --grade.", file=sys.stderr)
        return _CRASHED


if __name__ == "__main__":
    raise SystemExit(main(os.sys.argv[1:]))
