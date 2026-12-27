"""desktop_control.py — 0.25 Desktop Control Pack (app-launch + OS-action allowlist core).

`GovernedDesktop` (H15.3, `desktop_operator.py`) already gates *how* a desktop step runs —
read-only inline, mutating held for approval, hostile-UI injection aborts. What it does not
answer is *what may be launched or controlled at all*. This pack is that missing front door:
a strict, pure **allowlist** that turns a high-level request ("open the browser", "mute",
"start recording") into a governed desktop **step** — and refuses anything not explicitly on
the list, honestly, with a reason.

Security-critical design:

* **Allowlist, not passthrough.** Apps are named by a **canonical key** (``browser``,
  ``terminal``, ``editor`` …), never a binary path or shell string. The host owns the
  key→launcher map (an OS/deployment seam); the pack can therefore never be turned into an
  arbitrary-execution vector — a caller-supplied path or ``rm -rf`` simply isn't an allowlist
  key and is refused. As defense-in-depth the key is also rejected if it carries a path
  separator or shell metacharacter.
* **Validated OS actions.** Volume/brightness take a clamped 0–100 level; unknown actions or
  out-of-range values are refused, not coerced into something surprising.
* **Recording is consent-flagged.** Screen recording captures everything visible, so it is
  always mutating + approval-gated and carries an explicit privacy note; it is never started
  implicitly.
* **Plans, never actions.** Every entry point returns a plan (or a refusal). Execution goes
  through `desktop_run` or an injected `GovernedDesktop` (approval + injection guard); the pack
  itself performs no desktop I/O. Pure, deterministic, offline-testable.
* **No plan that cannot run.** A step is returned only when `desktop_run` has a rule for its
  action, in exactly the shape that rule accepts. An allowlisted action without a rule
  (volume, brightness, media, lock, sleep, recording) is refused: no driver performs it yet.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable
from typing import Any

from agents.core.desktop_operator import _DESKTOP_ARG_RULES, GovernedDesktop
from agents.core.kernel import Action, Decision, Verdict, kernel_enabled
from agents.core.kernel.metrics import KERNEL_METRICS

# Canonical launchable apps → display metadata only. The host resolves the key to a vetted
# launcher; the pack never stores or emits a binary path (that is the arbitrary-exec seam).
APPS: dict[str, dict] = {
    "browser":  {"label": "Web browser"},
    "terminal": {"label": "Terminal"},
    "editor":   {"label": "Code editor"},
    "files":    {"label": "File manager"},
    "music":    {"label": "Music player"},
    "mail":     {"label": "Mail client"},
    "calendar": {"label": "Calendar"},
    "notes":    {"label": "Notes"},
    "settings": {"label": "System settings"},
}

# OS control actions. `arg` names the single validated parameter (None = no parameter);
# `level` params clamp to 0–100. `screenshot` is the only read-only one (runs inline).
_PCT = "pct"
OS_ACTIONS: dict[str, dict] = {
    "volume_set":     {"arg": "level", "validate": _PCT, "mutating": True},
    "volume_mute":    {"arg": "on", "validate": "bool", "mutating": True},
    "brightness_set": {"arg": "level", "validate": _PCT, "mutating": True},
    "media_playpause": {"arg": None, "validate": None, "mutating": True},
    "media_next":     {"arg": None, "validate": None, "mutating": True},
    "media_prev":     {"arg": None, "validate": None, "mutating": True},
    "lock_screen":    {"arg": None, "validate": None, "mutating": True},
    "sleep_display":  {"arg": None, "validate": None, "mutating": True},
    "screenshot":     {"arg": None, "validate": None, "mutating": False},
}

RECORDING_OPS: tuple[str, ...] = ("start", "stop")

_APP_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")   # keys only — no paths, no shell


def _refuse(reason: str) -> dict:
    return {"ok": False, "reason": reason}


def _no_driver(action: str, name: str) -> dict | None:
    """The refusal for an allowlisted action that desktop_run cannot take, else None."""
    if action in _DESKTOP_ARG_RULES:
        return None
    return _refuse(f"no desktop driver performs {name} yet")


def _step(action: str, args: dict, *, mutating: bool, label: str, **extra) -> dict:
    return {"ok": True, "step": {"action": action, "args": args},
            "mutating": mutating, "requires_approval": mutating, "label": label, **extra}


def plan_launch(app: str) -> dict:
    """Plan a governed app launch, or refuse if the app is not allowlisted."""
    key = str(app or "").strip().lower()
    if not _APP_KEY_RE.match(key):
        return _refuse(f"not an app key: {app!r}")          # a path/shell string never matches
    if key not in APPS:
        return _refuse(f"app not on allowlist: {key}")
    return _step("launch", {"app": key},
                 mutating=True, label=f"Launch {APPS[key]['label']}")


def _validate_arg(spec: dict, value) -> tuple[bool, object]:
    kind = spec["validate"]
    if kind is None:
        return True, None
    if kind == _PCT:
        try:
            n = int(value)
        except (TypeError, ValueError):
            return False, None
        if not 0 <= n <= 100:
            return False, None
        return True, n
    if kind == "bool":
        if not isinstance(value, bool):
            return False, None
        return True, value
    return False, None


def plan_os_action(action: str, value=None) -> dict:
    """Plan a validated OS-control action, or refuse (unknown action / bad parameter)."""
    key = str(action or "").strip().lower()
    spec = OS_ACTIONS.get(key)
    if spec is None:
        return _refuse(f"os action not on allowlist: {key}")
    # Before the value: "invalid value" would send the caller back with a better one.
    unperformed = _no_driver(key, key)
    if unperformed is not None:
        return unperformed
    args: dict = {}
    if spec["arg"] is not None:
        ok, coerced = _validate_arg(spec, value)
        if not ok:
            return _refuse(f"invalid value for {key}: {value!r}")
        args[spec["arg"]] = coerced
    return _step(key, args, mutating=spec["mutating"], label=key.replace("_", " "))


def plan_recording(op: str) -> dict:
    """Plan a screen-recording start/stop — always consent-flagged + approval-gated."""
    key = str(op or "").strip().lower()
    if key not in RECORDING_OPS:
        return _refuse(f"unknown recording op: {op!r} (expected start/stop)")
    unperformed = _no_driver("record", "screen recording")
    if unperformed is not None:
        return unperformed
    return _step("record", {"op": key}, mutating=True,
                 label=f"{key.capitalize()} screen recording",
                 privacy="screen recording captures everything visible — held for explicit "
                         "approval, never started automatically")


def allowlist() -> dict:
    """The full inspectable surface — what this pack will and won't plan.

    ``no_driver`` names the entries of ``os_actions`` and ``recording`` that are refused
    because no desktop driver performs them yet.
    """
    waiting = [a for a in OS_ACTIONS if a not in _DESKTOP_ARG_RULES]
    if "record" not in _DESKTOP_ARG_RULES:
        waiting += RECORDING_OPS
    return {
        "apps": sorted(APPS),
        "os_actions": sorted(OS_ACTIONS),
        "read_only": sorted(a for a, s in OS_ACTIONS.items() if not s["mutating"]),
        "recording": list(RECORDING_OPS),
        "no_driver": sorted(waiting),
    }


def plan(kind: str, **kwargs) -> dict:
    """Dispatch one high-level request to the right planner (DRA-43).

    One dispatcher so the HTTP surface and the ToolRPC tool cannot disagree
    about what is allowlisted.

    A returned step can be sent to ``desktop_run`` (the tool or
    ``/api/desktop/run``) unchanged, or run in process by ``DesktopControl.run``.
    Either way a launch waits for approval.
    """
    key = str(kind or "").strip().lower()
    if key == "launch":
        return plan_launch(kwargs.get("app"))
    if key == "os_action":
        return plan_os_action(kwargs.get("action"), kwargs.get("value"))
    if key == "recording":
        return plan_recording(kwargs.get("op"))
    return _refuse(f"unknown plan kind: {key!r} (expected launch/os_action/recording)")


def _emit_audit_event(audit: Any, event: str, payload: dict[str, Any], *, actor: str = "jarvis") -> None:
    """Best-effort structured audit emission supporting both AuditLogger.log and IntentLog.record."""
    if audit is None:
        return
    with contextlib.suppress(Exception):
        if callable(getattr(audit, "log", None)):
            audit.log(event, payload)
        elif callable(getattr(audit, "record", None)):
            audit.record(actor, event, str(payload.get("status") or event), payload)


class DesktopControl:
    """Allowlist planner composed with the H15.3 governed executor and Action Kernel.

    ``run`` rechecks each admitted plan against the bound ``ActionKernel``, forwards
    permitted steps to ``GovernedDesktop`` (approval + injection guard), and emits structured
    audit entries
    for refused, kernel-denied, blocked, and executed steps; refused plans are dropped
    before they reach the desktop. Offline by default (``NullDesktopDriver``).

    The kernel decides with the hub's own policy, which this class cannot supply: whoever
    builds it while ``JARVIS_ACTION_KERNEL`` is on passes ``kernel``. Without one every step
    is denied as ``kernel_not_bound``.
    """

    def __init__(
        self,
        governed: GovernedDesktop | None = None,
        *,
        kernel: Callable[[Action], Decision] | None = None,
        audit: Any = None,
        agent: str = "jarvis",
    ) -> None:
        self._gov = governed or GovernedDesktop()
        self._kernel = kernel
        self._audit = audit
        self._agent = agent

    @staticmethod
    def allowlist() -> dict:
        return allowlist()

    def _authorize_plan(self, planned: dict) -> Decision | None:
        if self._kernel is None:
            if not kernel_enabled():
                return None
            KERNEL_METRICS.record("desktop.control", "deny", "kernel_not_bound")
            return Decision(Verdict.DENY, reason="kernel_not_bound")
        step = planned["step"]
        return self._kernel(Action(
            kind="desktop.control",
            agent=self._agent,
            title=str(planned.get("label") or step["action"]),
            payload={
                "action": step["action"],
                "args": dict(step.get("args") or {}),
                "mutating": bool(planned.get("mutating", True)),
            },
        ))

    async def run(self, plans: list[dict], *, approver=None, screenshot_text: str = "") -> dict:
        """Execute the *admitted* plans through the Action Kernel and governed desktop.

        Returns the governed result plus the plans that were refused at the allowlist
        or denied by the Action Kernel (never silently dropped). Nothing after the first plan
        that is refused, denied or blocked is carried out: those rows say ``not_run``.
        """
        refused = [{"reason": p.get("reason")} for p in (plans or []) if not p.get("ok")]
        for item in refused:
            _emit_audit_event(
                self._audit,
                "desktop.control.refused",
                {"status": "refused", "reason": item["reason"]},
                actor=self._agent,
            )

        permitted_steps: list[dict] = []
        denied_entries: list[dict] = []
        queue_forced_actions: set[int] = set()

        stopped_at: int | None = None       # how many permitted steps came before the first that is not

        for p in plans or []:
            if not p.get("ok"):
                stopped_at = len(permitted_steps) if stopped_at is None else stopped_at
                continue
            step = p["step"]
            try:
                decision = self._authorize_plan(p)
            except Exception:
                decision = Decision(Verdict.DENY, reason="kernel_error")
            if decision is not None and decision.verdict is Verdict.DENY:
                stopped_at = len(permitted_steps) if stopped_at is None else stopped_at
                reason = decision.reason or "kernel_denied"
                entry = {"action": step["action"], "status": "denied", "reason": reason}
                denied_entries.append(entry)
                _emit_audit_event(
                    self._audit,
                    "desktop.control.denied",
                    {
                        "status": "denied",
                        "action": step["action"],
                        "args": dict(step.get("args") or {}),
                        "reason": reason,
                    },
                    actor=self._agent,
                )
                continue
            idx = len(permitted_steps)
            permitted_steps.append(step)
            if decision is not None and decision.verdict is Verdict.QUEUE:
                queue_forced_actions.add(idx)

        def _effective_approver(action_name: str, action_args: dict) -> bool:
            if approver is None:
                return False
            return bool(approver(action_name, action_args))

        # If the kernel returned QUEUE on a read-only step, require explicit approver consent too.
        blocked_by_queue: list[dict] = []
        not_run: list[dict] = []
        final_steps: list[dict] = []
        for idx, step in enumerate(permitted_steps):
            if stopped_at is not None and idx >= stopped_at:
                not_run.append({"action": step["action"], "status": "not_run",
                                "reason": "earlier_step_did_not_succeed"})
                continue
            is_read_only = step["action"] in allowlist()["read_only"]
            if idx in queue_forced_actions and is_read_only and not _effective_approver(step["action"], dict(step.get("args") or {})):
                entry = {"action": step["action"], "status": "blocked", "reason": "kernel_queue_requires_approval"}
                blocked_by_queue.append(entry)
                stopped_at = idx
                _emit_audit_event(
                    self._audit,
                    "desktop.control.step",
                    {"status": "blocked", "action": step["action"], "args": dict(step.get("args") or {})},
                    actor=self._agent,
                )
            else:
                final_steps.append(step)

        if final_steps or not (denied_entries or blocked_by_queue or not_run):
            result = await self._gov.run(final_steps, screenshot_text=screenshot_text, approver=approver)
        else:
            result = {"ok": True, "ran": [], "stopped_early": False}

        for row in result.get("ran") or []:
            _emit_audit_event(
                self._audit,
                "desktop.control.step",
                {
                    "status": row.get("status", "unknown"),
                    "action": row.get("action"),
                },
                actor=self._agent,
            )

        if denied_entries or blocked_by_queue:
            result["ran"] = [*denied_entries, *blocked_by_queue, *(result.get("ran") or [])]
        if not_run:
            result["ran"] = [*(result.get("ran") or []), *not_run]
            result["ok"] = False
        if denied_entries:
            result["denied"] = denied_entries
        result["refused"] = refused
        return result
