"""
desktop_operator.py — H15.3 Governed desktop operator (isolated desktop).

The desktop analog of the H15.1 browser agent: operates an *isolated* virtual
desktop (PiP, no ambient credentials) under governance —

  * read-only steps (screenshot/read/wait/locate/list_windows/…) run inline;
  * mutating/irreversible steps (click/type/drag/key/…) require approval, and one that takes
    the front of the screen or the pointer says so on the card (``"foreground": true``);
  * an **injection classifier** scans on-screen text so a hostile UI can't steer
    the agent (reuses the H17.1 quarantine detector).

The desktop driver is injectable (``NullDesktopDriver`` offline; a real VM driver
is the host seam), so the whole governance layer is offline-testable.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Mapping
from typing import Any

from .automation_contracts import ContractTemplate, predicate
from .capability_actions import CapabilityActionAPI, PerformContext, PerformResult
from .desktop_drivers.actions import on_or_off, shown_title, whole_level, whole_notches
from .desktop_drivers.contract import (
    BACKGROUND_ACTIONS,
    DETAILS,
    DISCOVERY_ACTIONS,
    FOREGROUND_ACTIONS,
    MAX_WINDOW_ELEMENTS,
    OBSERVE_ACTIONS,
    SCROLL_DIRECTIONS,
    DriverError,
)
from .desktop_drivers.keys import KeyRefused, canonical_chord

logger = logging.getLogger("jarvis.desktop_operator")

_MAX_DESKTOP_STEPS = 100
_MAX_ACTION_CHARS = 64
_MAX_ARG_CHARS = 512
_MAX_DETAIL_CHARS = 300
_MAX_TYPE_CHARS = 20_000
#: Room for every text of every control that is read, so that nothing goes past the classifier.
_OBSERVED_FIELDS = ("name", "role", "text", "value", "automation_id")
_MAX_OBSERVATION_TEXT = MAX_WINDOW_ELEMENTS * len(_OBSERVED_FIELDS) * (_MAX_ARG_CHARS + 1)
_APP_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
#: What each action needs, in the order a card shows it. The driver's own vocabulary decides
#: which actions there are; ``tests/test_h307_desktop_driver_actions.py`` holds the two together.
_DESKTOP_ARG_RULES = {
    "observe": (),
    "screenshot": (),
    "list_apps": (),
    "list_windows": (),
    "read": ("query",),
    "locate": ("query",),
    "click": ("name",),
    "double_click": ("name",),
    "right_click": ("name",),
    "middle_click": ("name",),
    "drag": ("name", "to"),
    "type": ("name", "text"),
    "set_value": ("name", "value"),
    "scroll": ("name", "direction"),
    "focus": ("name",),
    "focus_app": ("window",),
    "key": ("chord",),
    "launch": ("app",),
    "volume_set": ("level",),
    "volume_mute": ("on",),
    "brightness_set": ("level",),
    "media_playpause": (),
    "media_next": (),
    "media_prev": (),
    "lock_screen": (),
    "sleep_display": (),
}
#: The arguments that are no text, each with the check that every driver uses too.
_CHECKED_VALUES = {"notches": whole_notches, "level": whole_level, "on": on_or_off}
_WINDOWED = (OBSERVE_ACTIONS - DISCOVERY_ACTIONS - {"screenshot"}) | BACKGROUND_ACTIONS | FOREGROUND_ACTIONS
#: What it may be given beside that.
_DESKTOP_OPTIONAL_ARGS = {
    action: (*(("notches",) if action == "scroll" else ()),
             *(("window",) if action in _WINDOWED and action != "focus_app" else ()),
             *(("foreground",) if action in BACKGROUND_ACTIONS | FOREGROUND_ACTIONS else ()))
    for action in _DESKTOP_ARG_RULES
}
#: The same for the model, in the words of a tool description.
DESKTOP_ARGS_HELP = (
    "click {name}, type {name, text}, set_value {name, value}, scroll {name, direction, notches 1-20}, "
    "focus {name}, double_click/right_click/middle_click {name}, drag {name, to}, key {chord}, "
    "focus_app {window}, launch {app}, read/locate {query}, volume_set/brightness_set {level: 0-100}, "
    "volume_mute {on: true or false}; the other actions take nothing. name is the exact name of a control. "
    "Add window (a title or the window text from list_windows) to act in one window only. "
    "key, focus, focus_app, drag and the other clicks take the front of the screen or the pointer: "
    "they need foreground: true. click, type, set_value and scroll leave both alone."
)

try:
    from .security.quarantine import detect_injection as _detect_injection
except Exception:  # pragma: no cover - security module always present
    def _detect_injection(text):
        return False

# Everything NOT explicitly read-only is treated as mutating (safe default).
_READ_ONLY = OBSERVE_ACTIONS | {"wait"}


def _desktop_step_contract_template() -> ContractTemplate:
    return ContractTemplate(
        kind="desktop_step",
        description="Mutating desktop steps must be explicit desktop actions held for approval.",
        constraints=(
            predicate(
                "desktop-kind",
                lambda view, _now: str(view.get("kind") or "").startswith("desktop."),
                reason="invalid_kind",
            ),
            predicate(
                "has-action",
                lambda view, _now: bool(str(view.get("action") or "").strip()),
                reason="no_action",
            ),
            predicate(
                "target-desktop",
                lambda view, _now: view.get("target") == "desktop",
                reason="target_mismatch",
            ),
            predicate(
                "mutating-only",
                lambda view, _now: view.get("mutating") is True,
                reason="not_mutating",
            ),
        ),
        requires_approval=True,
    )


DESKTOP_STEP_CONTRACT = _desktop_step_contract_template()


class DesktopProposalError(ValueError):
    """Bounded denial for a desktop proposal that cannot be persisted safely."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason
        self.detail = (detail or DETAILS.get(reason, ""))[:_MAX_DETAIL_CHARS]
        super().__init__(reason)


def proposal_refusal(exc: DesktopProposalError) -> dict[str, Any]:
    """What a route answers for it."""
    return {"ok": False, "reason": exc.reason, **({"detail": exc.detail} if exc.detail else {})}


def _checked_arg(key: str, value: Any) -> Any:
    """One argument as it is approved and as it is carried out, or a refusal before any card."""
    if key in _CHECKED_VALUES:
        try:
            return _CHECKED_VALUES[key](value)
        except DriverError as exc:
            raise DesktopProposalError(exc.reason) from None
    if key == "foreground":
        if value is not True:
            raise DesktopProposalError("invalid_argument")
        return True
    if key == "value" and type(value) in (int, float):
        value = repr(value)
    if not isinstance(value, str):
        raise DesktopProposalError("invalid_argument")
    if key == "text":
        if len(value) > _MAX_TYPE_CHARS:
            raise DesktopProposalError("argument_too_large")
        return value
    if len(value) > _MAX_ARG_CHARS:
        raise DesktopProposalError("argument_too_large")
    if key == "value":
        return value
    value = shown_title(value, _MAX_ARG_CHARS) if key == "window" else value.strip()
    if not value:
        raise DesktopProposalError("invalid_argument")
    if key == "app":
        value = value.lower()
        if not _APP_KEY_RE.fullmatch(value):
            raise DesktopProposalError("invalid_app_key")
    if key == "direction":
        value = value.lower()
        if value not in SCROLL_DIRECTIONS:
            raise DesktopProposalError("scroll_direction_required")
    if key == "chord":
        try:
            return canonical_chord(value)
        except KeyRefused as exc:
            raise DesktopProposalError(exc.reason, exc.detail) from None
    return value


def validate_desktop_run_args(raw: Mapping[str, Any]) -> dict[str, list[dict]]:
    """Validate and normalize the complete ToolRPC/route desktop proposal."""
    if not isinstance(raw, Mapping):
        raise DesktopProposalError("invalid_args")
    if set(raw) != {"steps"}:
        raise DesktopProposalError("unexpected_args")
    steps = raw.get("steps")
    if not isinstance(steps, list):
        raise DesktopProposalError("invalid_steps")
    if not steps:
        raise DesktopProposalError("empty_steps")
    if len(steps) > _MAX_DESKTOP_STEPS:
        raise DesktopProposalError("too_many_steps")

    sanitized = []
    for step in steps:
        if not isinstance(step, Mapping) or not set(step).issubset({"action", "args"}):
            raise DesktopProposalError("invalid_step")
        raw_action = step.get("action")
        if not isinstance(raw_action, str):
            raise DesktopProposalError("invalid_action")
        if len(raw_action) > _MAX_ACTION_CHARS:
            raise DesktopProposalError("invalid_action")
        action = raw_action.strip().lower()
        if not action:
            raise DesktopProposalError("invalid_action")
        rule = _DESKTOP_ARG_RULES.get(action)
        if rule is None:
            raise DesktopProposalError("unsupported_action")
        raw_args = step.get("args", {})
        if not isinstance(raw_args, Mapping):
            raise DesktopProposalError("invalid_args")
        required, allowed = rule, (*rule, *_DESKTOP_OPTIONAL_ARGS.get(action, ()))
        keys = set(raw_args)
        if not all(isinstance(key, str) for key in keys):
            raise DesktopProposalError("unexpected_action_args")
        if keys - set(allowed):
            raise DesktopProposalError("unexpected_action_args")
        if set(required) - keys:
            raise DesktopProposalError("missing_argument")

        args = {key: _checked_arg(key, raw_args[key]) for key in allowed if key in raw_args}
        if action in FOREGROUND_ACTIONS and args.get("foreground") is not True:
            raise DesktopProposalError("foreground_grant_required")
        sanitized.append({"action": action, "args": args})
    return {"steps": sanitized}


def _titles(result: Any) -> str:
    """Everything a program could have written into a list of windows or programs."""
    rows = [*(result.get("windows") or ()), *(result.get("apps") or ())] if isinstance(result, Mapping) else []
    return "\n".join(f"{row.get('title', '')} {row.get('app', '')}" for row in rows if isinstance(row, Mapping))


async def _maybe_await(v):
    import inspect
    return await v if inspect.isawaitable(v) else v


class NullDesktopDriver:
    """Offline default — records actions, performs no real desktop I/O."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def perform(self, action: str, args: dict) -> dict:
        self.calls.append({"action": action, "args": args})
        return {"status": "deferred", "action": action,
                "note": "no desktop driver — host seam"}


class DesktopActionExecutor:
    """Kernel-mediated execution boundary for optional real desktop drivers."""

    def __init__(self, driver, *, authorizer, context: PerformContext | None = None) -> None:
        if not callable(getattr(driver, "perform", None)):
            raise TypeError("desktop driver must expose perform")
        self.driver = driver
        self.api = CapabilityActionAPI(authorizer=authorizer)
        self.api.register("action:desktop.step", self._execute)
        # H287 — who every step of this executor is decided (and audited) for: the agent
        # that asked and the origin of the turn it asked in. None keeps the default; once
        # set, a step offered under another agent or origin is refused (see ``perform``).
        self.context = context

    async def _execute(self, step: dict[str, Any], _context: PerformContext) -> Any:
        action = step.get("action")
        args = step.get("args")
        if not isinstance(action, str) or not action.strip():
            return {"ok": False, "reason": "invalid_action"}
        if not isinstance(args, Mapping):
            return {"ok": False, "reason": "invalid_args"}
        return await _maybe_await(self.driver.perform(action, dict(args)))

    async def perform(
        self,
        step: Mapping[str, Any],
        context: PerformContext | None = None,
    ) -> PerformResult:
        requester = self.context
        if context is None:
            context = requester
        elif requester is not None and (
                getattr(context, "agent", None), getattr(context, "origin", None),
        ) != (requester.agent, requester.origin):
            # H287 — an executor built for one requester never acts as another: the step
            # is refused before the kernel is asked or the driver is touched.
            return PerformResult("refused", "action:desktop.step", "desktop.step",
                                 "desktop_identity_mismatch")
        action = step.get("action") if isinstance(step, Mapping) else None
        args = step.get("args") if isinstance(step, Mapping) else None
        normalized = {
            "action": action.strip().lower() if isinstance(action, str) else action,
            "args": dict(args) if isinstance(args, Mapping) else args,
            "risk_tier": (
                1
                if isinstance(action, str) and action.strip().lower() in _READ_ONLY
                else 2
            ),
        }
        return await self.api.perform("action:desktop.step", normalized, context)


class GovernedDesktop:
    def __init__(self, driver=None, *, action_executor=None) -> None:
        self._driver = driver or NullDesktopDriver()
        self._action_executor = action_executor
        #: The plan's hold on the desktop (``desktop_session.DesktopLease``), where there is one.
        self.lease: Any = None
        self._unread: set[str | None] = set()

    @property
    def driver(self) -> Any:
        return self._driver

    @staticmethod
    def is_mutating(action: Any) -> bool:
        return not isinstance(action, str) or action.lower() not in _READ_ONLY

    def classify_injection(self, screenshot_text: str) -> bool:
        return bool(_detect_injection(screenshot_text or ""))

    @staticmethod
    def _observation_text(elements: list) -> str:
        """Derive classifier input only from bounded live accessibility data."""
        chunks = []
        remaining = _MAX_OBSERVATION_TEXT
        for element in elements[:MAX_WINDOW_ELEMENTS]:
            if not isinstance(element, Mapping):
                continue
            values = []
            for key in _OBSERVED_FIELDS:
                value = element.get(key)
                if isinstance(value, str) and value:
                    values.append(value[:_MAX_ARG_CHARS])
            chunk = " ".join(values)
            if not chunk:
                continue
            chunks.append(chunk[:remaining])
            remaining -= len(chunks[-1])
            if remaining <= 0:
                break
        return "\n".join(chunks)[:_MAX_OBSERVATION_TEXT]

    async def _look(self, args: dict[str, Any]) -> tuple[list | None, str]:
        """One fresh accessibility observation: ``(its elements, "")`` or ``(None, why not)``."""
        if getattr(self._driver, "requires_kernel", False):
            if self._action_executor is None:
                return None, "kernel_required"
            try:
                outcome = await self._action_executor.perform({"action": "observe", "args": args})
            except Exception:
                logger.warning("desktop live observation failed")
                return None, "observation_failed"
            if not isinstance(outcome, PerformResult) or outcome.status != "completed":
                return None, (outcome.reason if isinstance(outcome, PerformResult) else "") or "observation_failed"
            observation = outcome.output
        else:
            try:
                observation = await _maybe_await(self._driver.perform("observe", args))
            except Exception:
                logger.warning("desktop live observation failed")
                return None, "observation_failed"
        if (
            not isinstance(observation, Mapping)
            or observation.get("ok") is not True
            or not isinstance(observation.get("elements"), list)
        ):
            reason = observation.get("reason") if isinstance(observation, Mapping) else None
            return None, reason if isinstance(reason, str) and reason else "invalid_observation"
        return observation["elements"], ""

    async def _hostile(self, text: str) -> bool:
        # A window full of text takes the classifier a while, and the hub goes on meanwhile.
        return bool(await asyncio.to_thread(self.classify_injection, text))

    async def _screened(self, window: str | None) -> str:
        """Read what a step will act in, before it does. "" when nothing speaks against it."""
        elements, reason = await self._look({} if window is None else {"window": window, "whole": True})
        if elements is None:
            return reason
        return "injection_detected" if await self._hostile(self._observation_text(elements)) else ""

    async def run_live(self, steps: "list[dict]", *, approver=None) -> dict:
        """Classify a fresh accessibility observation before any requested step.

        A plan that names its windows has exactly those read, whole; one that names none has
        the desktop read. A window that is not open yet is read when its turn comes."""
        places = dict.fromkeys(
            step["args"].get("window") if isinstance(step.get("args"), Mapping) else None
            for step in steps if step.get("action") not in DISCOVERY_ACTIONS)
        self._unread = set()
        for place in places:
            if self._taken_over():
                return self.stopped_before(steps, "human_control")
            reason = await self._screened(place)
            if reason == "window_not_found" and self._may_open(steps, place):
                self._unread.add(place)
            elif reason:
                return self._refused(reason)
        return await self.run(steps, approver=approver)

    def _may_open(self, steps: "list[dict]", window: str | None) -> bool:
        """Whether a step before the first one in *window* could be what opens it."""
        for step in steps:
            if (step.get("args") or {}).get("window") == window:
                return False
            if self.is_mutating(step.get("action")):
                return True
        return False

    def _taken_over(self) -> bool:
        return self.lease is not None and self.lease.taken_over()

    @staticmethod
    def _refused(reason: str, ran: "list[dict] | None" = None) -> dict:
        said = {"detail": DETAILS[reason]} if reason in DETAILS else {}
        return {"ok": False, "reason": reason, **said, "ran": ran or []}

    @classmethod
    def stopped_before(cls, steps: "list[dict]", reason: str) -> dict:
        """The answer for a plan of which nothing was tried."""
        return cls._refused(reason, [{"action": s.get("action", ""), "status": "not_run", "reason": reason}
                                     for s in steps])

    async def close(self) -> None:
        closer = getattr(self._driver, "close", None)
        if callable(closer):
            try:
                await _maybe_await(closer())
            except Exception:
                logger.warning("desktop driver close failed")

    async def preview(self, steps: "list[dict]") -> dict:
        out = []
        for s in steps or []:
            action = s.get("action", "")
            mut = self.is_mutating(action)
            out.append({"action": action, "mutating": mut,
                        "requires_approval": mut, "would_run": not mut})
        return {"steps": out}

    async def run(self, steps: "list[dict]", screenshot_text: str = "", approver=None) -> dict:
        """Run gated. Mutating steps need `approver(action, args)->bool`; an
        injection-classified screen aborts before anything runs.

        The first step that does not succeed ends the run: what follows was planned for a
        screen that the failed step should have made, so a text typed after a failed click
        could land anywhere. Each step that was left out is named, with status ``not_run``."""
        if screenshot_text and self.classify_injection(screenshot_text):
            return {"ok": False, "reason": "injection_detected", "ran": []}
        ran: list[dict] = []
        steps = list(steps or [])
        for index, s in enumerate(steps):
            action = s.get("action", "")
            args = s.get("args", {})
            window = args.get("window") if isinstance(args, Mapping) else None
            if self._taken_over():
                break
            if self.lease is not None:
                self.lease.at(index, str(action), str(window or ""))
            if not isinstance(action, str) or not action.strip():
                ran.append({
                    "action": action,
                    "status": "failed",
                    "reason": "invalid_action",
                })
                break
            if self.is_mutating(action):
                contract_payload = {
                    "kind": f"desktop.{action}",
                    "action": action,
                    "target": "desktop",
                    "mutating": True,
                    "args_keys": sorted(str(k) for k in args) if isinstance(args, dict) else [],
                }
                try:
                    decision = DESKTOP_STEP_CONTRACT.evaluate(contract_payload, now=time.time())
                except Exception:
                    logger.warning("desktop step contract evaluation failed", exc_info=True)
                    ran.append({"action": action, "status": "blocked", "reason": "contract_error"})
                    break
                if not decision.admissible:
                    ran.append({
                        "action": action,
                        "status": "blocked",
                        "reason": decision.reason or "contract_denied",
                    })
                    break
                approved = False
                if approver is not None:
                    try:
                        approved = bool(await _maybe_await(approver(action, args)))
                    except Exception:
                        approved = False
                if not approved:
                    ran.append({"action": action, "status": "blocked", "reason": "approval_required"})
                    break
            if window in self._unread and action not in DISCOVERY_ACTIONS:
                reason = await self._screened(window)
                if reason:
                    ran.append({"action": action, "status": "blocked", "reason": reason})
                    break
                self._unread.discard(window)
            if getattr(self._driver, "requires_kernel", False):
                if self._action_executor is None:
                    ran.append({
                        "action": action,
                        "status": "blocked",
                        "reason": "kernel_required",
                    })
                    break
                try:
                    outcome = await self._action_executor.perform({"action": action, "args": args})
                except Exception:
                    logger.warning("desktop action executor failed")
                    ran.append({
                        "action": action,
                        "status": "failed",
                        "reason": "kernel_error",
                    })
                    break
                if not isinstance(outcome, PerformResult):
                    ran.append({
                        "action": action,
                        "status": "failed",
                        "reason": "kernel_error",
                    })
                    break
                if outcome.status != "completed":
                    if outcome.status == "queued":
                        status = "queued"
                        fallback_reason = "approval_required"
                    elif outcome.status == "failed":
                        status = "failed"
                        fallback_reason = "kernel_error"
                    elif outcome.status in {"disabled", "refused"}:
                        status = "blocked"
                        fallback_reason = "kernel_refused"
                    else:
                        status = "failed"
                        fallback_reason = "kernel_error"
                    ran.append({
                        "action": action,
                        "status": status,
                        "reason": outcome.reason or fallback_reason,
                    })
                    break
                res = outcome.output
                if not isinstance(res, Mapping) or res.get("ok") is not True:
                    reason = res.get("reason") if isinstance(res, Mapping) else None
                    if not isinstance(reason, str) or not reason:
                        reason = "invalid_result"
                    failed = {
                        "action": action,
                        "status": "failed",
                        "reason": reason,
                    }
                    detail = res.get("detail") if isinstance(res, Mapping) else None
                    if isinstance(detail, str) and detail:
                        failed["detail"] = detail[:_MAX_DETAIL_CHARS]
                    ran.append(failed)
                    break
            else:
                res = await self._driver.perform(action, args)
                if isinstance(res, Mapping) and res.get("ok") is False:
                    ran.append({"action": action, "status": "failed", "reason": str(res.get("reason") or "failed")})
                    break
            if action in DISCOVERY_ACTIONS and await self._hostile(_titles(res)):
                ran.append({"action": action, "status": "blocked", "reason": "injection_detected"})
                break
            ran.append({"action": action, "status": "ran", "result": res})
        for row in ran:
            if row["status"] != "ran" and "detail" not in row and row.get("reason") in DETAILS:
                row["detail"] = DETAILS[row["reason"]]
        # Each step above added one row, so the rows count the steps that were tried.
        left = steps[len(ran):]
        why = "human_control" if self._taken_over() else "earlier_step_did_not_succeed"
        ran += [{"action": s.get("action", ""), "status": "not_run", "reason": why} for s in left]
        if left and why == "human_control":
            return self._refused(why, ran)
        return {"ok": all(item.get("status") == "ran" for item in ran), "ran": ran}
