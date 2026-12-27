"""
watchers.py — Proactive Personal Event Watchers (Antigravity additions).

Similar to the Proactive OS Observer (`observer.py`), this module monitors personal
data streams (Gmail, Google Calendar, balance readers, Apple Health companion)
and turns state changes or important events into autonomy tasks.

It uses the same state-change debouncing system to prevent alert spam:
- If a low balance is detected, a single alert is submitted. Once the balance
  rises above the threshold, a recovery is fired, clearing the active state.
- Urgent emails and upcoming meetings are tracked by their unique IDs.
- Health sleep and stress (HRV) anomalies are flagged and debounced.

Offline testability is guaranteed: if plugins are missing, not configured,
or throw HTTP exceptions, the probes degrade gracefully to return empty lists
or mock data.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone, timedelta
from typing import Callable, Optional

from .observer import Signal, Severity, Finding, RiskTier, notice_title
from ..kernel.budget import one_request
from ..plugins.degradation import is_degraded
from ..security.taint import TaintedStr

logger = logging.getLogger("jarvis.autonomy.watchers")

# How recently a same-key generated task must have been submitted for a fresh
# alert to be treated as a duplicate (debounce window). Survives a process
# restart because the autonomy queue is a durable SQLite store — the in-memory
# EventWatcher._state map does not (see _already_submitted).
SUBMIT_DEDUPE_WINDOW = timedelta(hours=12)


class EmailProbe:
    """Monitors Gmail for new unread priority/urgent messages.

    Flags an alert for any email matching urgent keywords (e.g. 'urgent', 'critical')
    or important senders, debounced by message ID.
    """

    def __init__(self, gmail_plugin=None, priority_senders: list[str] = None, get_setting=None):
        self.plugin = gmail_plugin
        self._default_priority_senders = priority_senders or []
        self.get_setting = get_setting

    @property
    def priority_senders(self) -> list[str]:
        if self.get_setting:
            try:
                val = self.get_setting("autonomy.priority_senders", self._default_priority_senders)
                if isinstance(val, list):
                    return val
            except Exception:
                logger.warning("Failed to read autonomy.priority_senders setting", exc_info=True)
        return self._default_priority_senders

    async def __call__(self) -> list[Signal]:
        if self.plugin is None or not hasattr(self.plugin, "list_messages"):
            return []

        try:
            # Check last 5 messages
            messages = await self.plugin.list_messages(max_results=5)
            if not messages or "error" in messages[0]:
                return []

            signals: list[Signal] = []
            for msg in messages:
                msg_id = msg.get("id")
                if not msg_id:
                    continue

                subject = (msg.get("subject") or "").lower()
                sender = (msg.get("from") or "").lower()
                snippet = (msg.get("snippet") or "").lower()

                # Determine if priority/urgent
                is_urgent = any(kw in subject or kw in snippet for kw in ["urgent", "critical", "alerta", "atentie"])
                is_priority_sender = any(s and s in sender for s in self.priority_senders)

                if is_urgent or is_priority_sender:
                    severity = Severity.CRITICAL if "critical" in subject else Severity.WARN
                    signals.append(Signal(
                        key=f"email.urgent.{msg_id}",
                        healthy=False,
                        severity=severity,
                        detail=TaintedStr(
                            f"Urgent email from {msg.get('from')}: '{msg.get('subject')}'",
                            source=f"email:{msg_id}",
                        ),
                        agent="stark"
                    ))
                else:
                    # Healthy state for this message ID (resolves alert if it was previously flagged)
                    signals.append(Signal(
                        key=f"email.urgent.{msg_id}",
                        healthy=True,
                        agent="stark"
                    ))
            return signals
        except Exception as e:
            logger.warning(f"EmailProbe failed: {e}")
            return []


class CalendarProbe:
    """Monitors Google Calendar for upcoming meetings starting in less than 30 minutes."""

    def __init__(self, calendar_plugin=None, lead_time_min: int = 30, get_setting=None):
        self.plugin = calendar_plugin
        self._default_lead_time_min = lead_time_min
        self.get_setting = get_setting

    @property
    def lead_time_min(self) -> int:
        if self.get_setting:
            try:
                return int(self.get_setting("autonomy.calendar_lead_time", self._default_lead_time_min))
            except Exception:
                logger.warning("Failed to read autonomy.calendar_lead_time setting", exc_info=True)
        return self._default_lead_time_min

    async def __call__(self) -> list[Signal]:
        if self.plugin is None or not hasattr(self.plugin, "get_today_events"):
            return []

        try:
            events = await self.plugin.get_today_events()
            if not events or (isinstance(events, list) and len(events) > 0 and "error" in events[0]):
                return []

            now_ts = datetime.now(timezone.utc).timestamp()
            signals: list[Signal] = []

            for ev in events:
                title = ev.get("title", "(no title)")
                ts_str = ev.get("ts")
                
                # Parse timestamp
                event_ts = self._parse_ts(ts_str)
                if event_ts is None:
                    continue

                time_diff_sec = event_ts - now_ts
                event_id = ev.get("id") or f"{title}_{event_ts}"
                key = f"calendar.meeting.{event_id}"

                # Trigger when starting in less than lead_time_min, but not in the past
                if 0 < time_diff_sec < (self.lead_time_min * 60):
                    min_left = int(time_diff_sec / 60)
                    signals.append(Signal(
                        key=key,
                        healthy=False,
                        severity=Severity.WARN,
                        detail=f"Meeting '{title}' starting in {min_left} mins!",
                        agent="pepper"
                    ))
                else:
                    # Healthy state (clears past alerts)
                    signals.append(Signal(
                        key=key,
                        healthy=True,
                        agent="pepper"
                    ))
            return signals
        except Exception as e:
            logger.warning(f"CalendarProbe failed: {e}")
            return []

    def _parse_ts(self, ts_str: str) -> Optional[float]:
        if not ts_str:
            return None
        try:
            if "T" in ts_str:
                dt = datetime.fromisoformat(ts_str)
            else:
                dt = datetime.fromisoformat(ts_str).replace(hour=0, minute=0, tzinfo=timezone.utc)
            return dt.timestamp()
        except (ValueError, TypeError):
            return None


#: The probe's own words with the owner's figures in them; a brief lists them as titles.
BANK_ALERT = re.compile(r"\bbalance on [\w-]+ \(|\bLow runway alert: only ", re.IGNORECASE)


class FinanceProbe:
    """Monitors financial accounts for low balances or runway issues."""

    def __init__(self, balance_plugin=None, min_ron: float = 2000.0, min_eur: float = 400.0, get_setting=None):
        self.plugin = balance_plugin
        self._default_min_ron = min_ron
        self._default_min_eur = min_eur
        self.get_setting = get_setting

    @property
    def min_ron(self) -> float:
        if self.get_setting:
            try:
                return float(self.get_setting("autonomy.finance_min_ron", self._default_min_ron))
            except Exception:
                logger.warning("Failed to read autonomy.finance_min_ron setting", exc_info=True)
        return self._default_min_ron

    @property
    def min_eur(self) -> float:
        if self.get_setting:
            try:
                return float(self.get_setting("autonomy.finance_min_eur", self._default_min_eur))
            except Exception:
                logger.warning("Failed to read autonomy.finance_min_eur setting", exc_info=True)
        return self._default_min_eur

    async def __call__(self) -> list[Signal]:
        if self.plugin is None or not hasattr(self.plugin, "get_balances"):
            return []

        try:
            balances = await self.plugin.get_balances()
            if is_degraded(balances):
                balances = {}
            signals: list[Signal] = []

            # Check individual accounts
            for source, accounts in balances.items():
                if not isinstance(accounts, list):
                    continue
                for acct in accounts:
                    acct_id = acct.get("account", "unknown")
                    balance = float(acct.get("balance", 0.0))
                    currency = acct.get("currency", "RON").upper()
                    
                    # A file may not state it; the higher limit, the one in lei, then warns early.
                    threshold = self.min_ron if currency in {"RON", ""} else self.min_eur
                    currency = currency or "(currency not stated)"
                    key = f"finance.balance.{acct_id}"

                    if balance < threshold:
                        signals.append(Signal(
                            key=key,
                            healthy=False,
                            severity=Severity.WARN,
                            detail=f"Low balance on {source.upper()} ({acct_id}): {balance:.2f} {currency} (threshold {threshold:.2f})",
                            agent="gecko"
                        ))
                    else:
                        signals.append(Signal(
                            key=key,
                            healthy=True,
                            detail=f"Balance on {source.upper()} ({acct_id}) is healthy: {balance:.2f} {currency}",
                            agent="gecko"
                        ))

            # Check monthly runway
            if hasattr(self.plugin, "get_burn_rate"):
                burn = await self.plugin.get_burn_rate()
                if is_degraded(burn) or burn.get("runway_months") is None:
                    return signals
                runway = float(burn["runway_months"])
                if runway < 3.0:
                    signals.append(Signal(
                        key="finance.runway",
                        healthy=False,
                        severity=Severity.CRITICAL,
                        detail=f"Low runway alert: only {runway:.1f} months remaining!",
                        agent="gecko"
                    ))
                else:
                    signals.append(Signal(
                        key="finance.runway",
                        healthy=True,
                        detail=f"Financial runway is safe: {runway:.1f} months.",
                        agent="gecko"
                    ))

            return signals
        except Exception as e:
            logger.warning(f"FinanceProbe failed: {e}")
            return []


class HealthProbe:
    """Monitors Apple Health summary data for sleep duration or HRV strain."""

    def __init__(self, health_plugin=None, min_sleep_hrs: float = 5.0, min_hrv_ms: float = 30.0, get_setting=None):
        self.plugin = health_plugin
        self._default_min_sleep_hrs = min_sleep_hrs
        self._default_min_hrv_ms = min_hrv_ms
        self.get_setting = get_setting

    @property
    def min_sleep_hrs(self) -> float:
        if self.get_setting:
            try:
                return float(self.get_setting("autonomy.health_min_sleep", self._default_min_sleep_hrs))
            except Exception:
                logger.warning("Failed to read autonomy.health_min_sleep setting", exc_info=True)
        return self._default_min_sleep_hrs

    @property
    def min_hrv_ms(self) -> float:
        if self.get_setting:
            try:
                return float(self.get_setting("autonomy.health_min_hrv", self._default_min_hrv_ms))
            except Exception:
                logger.warning("Failed to read autonomy.health_min_hrv setting", exc_info=True)
        return self._default_min_hrv_ms

    async def __call__(self) -> list[Signal]:
        if self.plugin is None or not hasattr(self.plugin, "get_summary"):
            return []
        # The plugin starts with an example address: ask nothing on the network until one is set.
        available = getattr(self.plugin, "available", None)
        if callable(available) and not available():
            return []

        try:
            summary = await self.plugin.get_summary(days=1)
            signals: list[Signal] = []

            # Parse Sleep
            sleep_data = summary.get("sleep", [])
            if sleep_data and isinstance(sleep_data, list):
                # Calculate total sleep hours
                # Sleep records are typically list of dicts with hours/duration
                total_sleep = 0.0
                for record in sleep_data:
                    total_sleep += float(record.get("hours", record.get("duration", 0.0)))
                
                if total_sleep > 0:
                    if total_sleep < self.min_sleep_hrs:
                        signals.append(Signal(
                            key="health.sleep",
                            healthy=False,
                            severity=Severity.WARN,
                            detail=f"Short sleep duration: only {total_sleep:.1f} hours logged last night.",
                            agent="hercules"
                        ))
                    else:
                        signals.append(Signal(
                            key="health.sleep",
                            healthy=True,
                            detail=f"Sleep duration is healthy: {total_sleep:.1f} hours.",
                            agent="hercules"
                        ))

            # Parse HRV
            hrv_data = summary.get("hrv", [])
            if hrv_data and isinstance(hrv_data, list):
                # Check average HRV last night
                avg_hrv = 0.0
                hrv_vals = [float(r.get("value", r.get("hrv", 0.0))) for r in hrv_data if r.get("value", r.get("hrv"))]
                if hrv_vals:
                    avg_hrv = sum(hrv_vals) / len(hrv_vals)
                
                if avg_hrv > 0:
                    if avg_hrv < self.min_hrv_ms:
                        signals.append(Signal(
                            key="health.hrv",
                            healthy=False,
                            severity=Severity.WARN,
                            detail=f"Low HRV strain: average HRV is {avg_hrv:.1f} ms last night.",
                            agent="hercules"
                        ))
                    else:
                        signals.append(Signal(
                            key="health.hrv",
                            healthy=True,
                            detail=f"HRV is healthy: {avg_hrv:.1f} ms.",
                            agent="hercules"
                        ))

            return signals
        except Exception as e:
            logger.warning(f"HealthProbe failed: {e}")
            return []


def _eta_seconds(t_ingress) -> Optional[float]:
    """Seconds until a unix-seconds ingress time, or ``None`` if unknown/past.

    Used to order due passes soonest-first when the per-tick cap has to choose
    which alerts to surface.
    """
    try:
        delta = float(t_ingress) - datetime.now(timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None
    return delta if delta > 0 else None


def _eta_text(t_ingress) -> str:
    """Render ' in ~Nm' from a unix-seconds ingress time, or '' if unknown/past."""
    delta = _eta_seconds(t_ingress)
    if delta is None:
        return ""
    mins = int(delta // 60)
    return f" in ~{mins}m" if mins else " imminently"




# ── the event watcher ────────────────────────────────────────────────
class EventWatcher:
    """Aggregates probes, debounces events, and feeds the autonomy worker.

    Identical state-change debouncing logic as ProactiveObserver.
    """

    def __init__(self, worker, probes: list[Callable[[], list[Signal]]] = None):
        self.worker = worker
        self.probes = probes or []
        self._state: dict[str, bool] = {}  # key -> last-known healthy

    def evaluate(self, signals: list[Signal]) -> list[Finding]:
        findings: list[Finding] = []
        for sig in signals:
            was_healthy = self._state.get(sig.key, True)
            if was_healthy and not sig.healthy:
                findings.append(Finding(sig, "alert"))
            elif not was_healthy and sig.healthy:
                findings.append(Finding(sig, "recovery"))
            self._state[sig.key] = sig.healthy
        return findings

    async def _gather(self) -> list[Signal]:
        signals: list[Signal] = []
        for probe in self.probes:
            try:
                res = await probe()
                signals.extend(res or [])
            except Exception as e:
                logger.warning(f"EventWatcher probe failed: {e}")
        return signals

    async def observe(self) -> dict:
        signals = await self._gather()
        findings = self.evaluate(signals)
        submitted = 0
        # One pass is one action per kind to the loop breaker, however many events are due.
        with one_request():
            for finding in findings:
                try:
                    if finding.is_alert and self._already_submitted(finding.signal.key):
                        # Durable dedupe: a process restart wipes self._state, so every
                        # still-due event would re-fire as a fresh "alert" transition.
                        # The autonomy queue persists across restarts, so we suppress an
                        # alert whose key was already submitted inside the debounce
                        # window — no re-flood on boot.
                        continue
                    await self._submit(finding)
                    submitted += 1
                except Exception as e:
                    logger.warning(f"EventWatcher submit failed for {finding.signal.key}: {e}")
        return {
            "sampled": len(signals),
            "findings": len(findings),
            "submitted": submitted,
            "unhealthy": [k for k, ok in self._state.items() if not ok],
        }

    def _already_submitted(self, key: str) -> bool:
        """True if a generated task with this ``payload['key']`` was already
        submitted inside ``SUBMIT_DEDUPE_WINDOW``.

        Consulted against the *durable* autonomy queue (SQLite), so it holds
        across a process restart where the in-memory ``_state`` debounce map is
        empty. Fail-open: if the queue can't be read, we do NOT suppress (an
        occasional duplicate alert is safer than silently dropping a real one).
        """
        queue = getattr(self.worker, "queue", None)
        lister = getattr(queue, "list", None)
        if lister is None:
            return False
        cutoff = datetime.now(timezone.utc) - SUBMIT_DEDUPE_WINDOW
        try:
            recent = lister(origin="generated", limit=200)
        except Exception as e:
            logger.warning(f"EventWatcher dedupe lookup failed for {key}: {e}")
            return False
        for task in recent:
            payload = getattr(task, "payload", None) or {}
            if payload.get("key") != key:
                continue
            try:
                created = datetime.fromisoformat(task.created_at)
            except (TypeError, ValueError):
                continue
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if created >= cutoff:
                return True
        return False

    async def _submit(self, finding: Finding):
        sig = finding.signal
        if finding.transition == "recovery":
            return await self.worker.submit(
                agent=sig.agent,
                kind="monitor.recovery",
                title=notice_title(sig.detail, sig.key, prefix="✓ Resolved: "),
                payload={"key": sig.key, "risk_tier": int(RiskTier.READ_ONLY)},
                origin="generated",
            )

        # Alerts are submitted as READ_ONLY -> auto-approved and surfaced in HUD /
        # brief. NB: READ_ONLY skips the InterruptBudget entirely (that budget only
        # caps ASK/push interrupts), so alert volume is bounded upstream by each
        # probe's per-tick cap + the EventWatcher debounce, not by the budget.
        prefix = "⚠️ " if sig.severity >= Severity.CRITICAL else "🔔 "
        return await self.worker.submit(
            agent=sig.agent,
            kind="monitor.alert",
            title=notice_title(sig.detail, sig.key, prefix=prefix),
            payload={"key": sig.key, "severity": sig.severity.name, "risk_tier": int(RiskTier.READ_ONLY)},
            origin="generated",
        )
