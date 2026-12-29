"""G17 — running an owner hook, and the two entry points the hub calls.

**One run** (:func:`run_hook`) is governed end to end, and every refusal is a named reason:

1. **off states** — ``JARVIS_HOOKS`` (default on) is the owner's switch for every hook,
   safe mode runs none (the ``owner_hooks`` layer), the emergency stop runs none. In an off
   state *nothing runs and nothing is blocked*, not even by a guard (:data:`OFF_STATES`);
2. the hub must have an **admin credential**: on a box that never had one, the hub trusts
   any local process as the owner, so a hook could decide approval cards over loopback.
   Hooks refuse to run there (``admin_credential_required``), and defining one is refused;
3. the hook must still be ``active`` and its files must still have the content the owner
   approved (``changed_since_approval`` otherwise; re-hashed when a file's stat changed);
4. **the durable approval queue must hold a person's acceptance of this exact hook**
   (:func:`agents.core.hooks.store.approval_verified`): ``hooks.json`` is never its own
   proof, so a row any other writer put there is ``not_approved`` and does not run (and
   blocks nothing). This is checked whether or not the Action Kernel is on;
5. **the run is bound to the ``hook.exec`` action contract whether or not the Action Kernel
   is on** (H514). The contract (:data:`agents.core.hooks.store.HOOK_EXEC_CONTRACT`, the one
   the capability manifest names) is judged first, on the view the run's receipt is cut
   from: the event is the one the owner approved, the argv matches its fingerprint and
   clears the hardline denylist, the working directory is the private run directory, the
   timeout is within the approved one, and the receipt names the hook's binding digest and
   the task that activated it (``contract_denied:<reason>`` otherwise). Then:

   * with the kernel on (``JARVIS_ACTION_KERNEL``), the run crosses it as ``hook.exec`` at
     risk tier 3. The kernel grants it only through that receipt, re-verified against the
     store and the queue (:func:`agents.core.hooks.store.receipt_matches`), and its kill
     switch, plan mode, read-only review floor and policy mode ``off`` refuse it
     (``kernel_denied`` / ``kernel_queued``);
   * **with the kernel off (the default) the kernel is not called, and the same floors are
     read directly** (:func:`_floors_without_kernel`): no reachable approval policy
     (``governance_unavailable``), a conversation in plan mode (``plan_mode``), a read-only
     review (``read_only_review``), approval mode ``off`` (``approval_mode_off``), and a
     receipt that no longer names the store's active hook (``receipt_mismatch``).

   Each of these is a failure, not an off state: no process starts and a guard blocks;
6. the program runs through the governed local host transport
   (:class:`agents.core.environments.local_transport.LocalHostTransport`) in its own
   process group: the argv verbatim (no shell, no interpolation), the hardline denylist
   again, a private working directory (``<data>/hooks/run``), an environment scrubbed of
   every secret-looking variable, the hook's timeout, and output capped at 8 KB. The whole
   group is killed at the timeout, and while it runs it is killed as soon as hooks are
   switched off, safe mode or the emergency stop comes on, or the hook is switched off or
   removed. **The event is one JSON object on stdin**; a tool call's arguments are cut to
   size and masked with the approval events' scanners first.

**The wire protocol** follows Hermes's shell hooks so scripts move between the two:
stdin carries ``hook_event_name`` (the Hermes name, e.g. ``pre_tool_call``, or the Nerva one for an event Hermes lacks), ``event`` (the
Nerva name), ``tool_name``, ``tool_input`` (``tool.before`` only), ``session_id``, ``cwd`` and
``extra``. ``verify.before_stop`` (:func:`before_stop`) is answered the same way and holds the
model's answer instead of a call. For ``tool.before`` a hook blocks the call with exit code 2, or with
``{"action": "block", "message": …}`` / ``{"decision": "block", "reason": …}`` on stdout.
**Nothing else is honoured**: ``allow``/``approve`` and ``modify`` directives are recorded
as ignored, so a hook can never turn a refusal into a run or change a call's arguments, and
it runs *before* the approval queue and the kernel judge the call, which still decide
everything they decided before.

``command.before`` and ``message.before`` (:func:`decide`, H080) are answered the same way, and
may also give the answer to show (``handled``, a command only) or other words for the command or
the message (``rewrite``). They are asked after the sender was admitted and after the access
gate, whose refusals no hook sees; the caller names what replaced words may be, and refuses the rest
(``agents.core.command_hooks``, ``agents.core.channels.message_hooks``). For every other event,
nothing a hook prints is read.

**Failure.** A hook that fails (refused for a reason that is not an off state, timed out,
crashed, exited with neither 0 nor 2, printed something that is not a JSON object, or ran out
of the per-call budget of :data:`TOOL_BEFORE_BUDGET_S`) **blocks the call when the owner
marked it a guard** (fail closed) and lets it through otherwise (fail open). A hook store
that cannot be read blocks every tool call, since its guards cannot run. Either way the run
is audited with its outcome. A block reason is masked, and the model sees it fenced as
untrusted text.

**Audit.** Every run lands in the intent log (``hook.run``, actor ``hook:<id>``) and in a
bounded in-memory list the HUD and ``nerva hooks list`` show. The intent-log row carries the
run's receipt (:func:`_receipt`), so it names the approval behind the run by itself: with the
kernel off no other row is written.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import functools
import hashlib
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agents.core.event_lanes import EventLanes

from . import store

logger = logging.getLogger("jarvis.hooks.runner")

OUTPUT_CAP_BYTES = 8_000
MAX_STDIN_BYTES = 64 * 1024
MESSAGE_CHARS = 400
EXCERPT_CHARS = 300
MAX_CONCURRENT = 4
#: How many events may wait for one program that watches, and for all of them together.
MAX_PENDING_OBSERVERS = 32
MAX_PENDING_TOTAL = 256
#: The most wall-clock time all ``tool.before`` hooks together may take for one tool call, and
#: all ``verify.before_stop`` hooks for one answer.
TOOL_BEFORE_BUDGET_S = 60
#: The same for all ``command.before`` hooks of one command, and all ``message.before`` hooks of
#: one message: a person waits for the answer.
DECIDE_BUDGET_S = 30
#: What a hook may print as the answer to a command, and how much of a text it reads.
ANSWER_CHARS = 4_000
SHOWN_BYTES = 40_000
#: How often a running hook is checked against a switch-off, safe mode or the emergency stop.
STOP_POLL_S = 0.5
#: Characters of one string in ``tool_input`` kept (before masking), and of all of them.
INPUT_STRING_CHARS = 16_000
INPUT_TOTAL_CHARS = 48_000
#: Refusals that mean "hooks are off here": nothing runs and nothing is blocked, not even
#: by a guard. Every other refusal is a failure (a guard blocks on it).
OFF_STATES = frozenset({"hooks_switched_off", "safe_mode", "kill_switch_engaged", "not_approved",
                        "hook_switched_off"})
RUN_LOG_SIZE = 200
BLOCK_EXIT_CODE = 2
DEFAULT_BLOCK_MESSAGE = "Blocked by an owner hook."

_RUNS: collections.deque = collections.deque(maxlen=RUN_LOG_SIZE)
_RUNS_LOCK = threading.Lock()
_SLOTS: dict[int, asyncio.Semaphore] = {}
#: H567: one line per program, so it hears events in the order they happened, one at a time.
_LANES = EventLanes(each=MAX_PENDING_OBSERVERS, total=MAX_PENDING_TOTAL)
_STATE = {"loop": None, "dropped": 0}
_HASH_CACHE: dict[tuple, str] = {}
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


# ── seams (tests and the action-auth matrix replace these) ──────────────────────

def admin_credential_configured() -> bool:
    """Whether the hub has an admin credential (``agents.web._admin_configured``). With no
    hub loaded (a CLI process, a bare test) the answer is no: hooks never run there."""
    web = sys.modules.get("agents.web")
    probe = getattr(web, "_admin_configured", None)
    try:
        return bool(probe()) if callable(probe) else False
    except Exception:  # noqa: BLE001 — cannot tell: refuse
        return False


def kernel_for(orch: Any):
    """The bound kernel (``make_action_kernel``), or None when no policy is reachable."""
    from agents.core.kernel.binding import make_action_kernel

    return make_action_kernel(orch)


def transport_for(timeout_s: int):
    from agents.core.environments.local_transport import LocalHostTransport

    return LocalHostTransport([store.run_dir()], default_timeout=timeout_s,
                              max_timeout=store.TIMEOUT_CEILING_S, max_output=OUTPUT_CAP_BYTES,
                              network_label="hooks")


def _halted(orch: Any) -> bool:
    switch = getattr(orch, "kill_switch", None)
    halted = getattr(switch, "is_halted", None)
    try:
        return bool(callable(halted) and halted("global"))
    except Exception:  # noqa: BLE001 — a stop that cannot be read is treated as engaged
        return True


def _off_state(orch: Any) -> str | None:
    """Why no hook may run at all right now (nothing runs, nothing is blocked), or None."""
    from agents.core import safe_mode

    if not store.hooks_switched_on():
        return "hooks_switched_off"
    if safe_mode.enabled():
        safe_mode.note("owner_hooks")
        return "safe_mode"
    if _halted(orch):
        return "kill_switch_engaged"
    return None


def _stop_reason(row: dict, orch: Any) -> str | None:
    """Why a hook already running must be stopped now (its process group is killed)."""
    try:
        off = _off_state(orch)
        if off is not None:
            return off
        now = store.get(row["id"])
        if now is None or now.get("status") != "active":
            return "hook_switched_off"
    except Exception:  # noqa: BLE001 — cannot tell: keep running to its own timeout
        logger.debug("hook stop check failed", exc_info=True)
    return None


def _orch(orch: Any = None) -> Any:
    if orch is not None:
        return orch
    from agents.core.app_state import get_orch

    return get_orch()


# ── checks before a run ─────────────────────────────────────────────────────────

def _file_unchanged(identity: dict) -> bool:
    """Whether the bound file still has the approved content. The digest is recomputed
    whenever the file's stat (including ctime, which no one can set) changed."""
    from agents.core.voice.local_providers import file_identity

    path = str(identity.get("path") or "")
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return False
    key = (path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    digest = _HASH_CACHE.get(key)
    if digest is None:
        now = file_identity(Path(path))
        if now is None:
            return False
        digest = now["sha256"]
        if len(_HASH_CACHE) > 256:
            _HASH_CACHE.clear()
        _HASH_CACHE[key] = digest
    return digest == identity.get("sha256")


def binding_current(row: dict) -> bool:
    """The argv still resolves to the bound files and each has its approved content."""
    problems, files = store.inspect_argv(row["argv"])
    if problems or [str(f) for f in files] != [i.get("path") for i in row["identities"]]:
        return False
    return all(_file_unchanged(identity) for identity in row["identities"])


def _limit(row: dict, timeout_s: int | None) -> int:
    """How long this run may take: the approved timeout, or less when the caller has less."""
    return row["timeout_s"] if timeout_s is None else max(1, min(int(timeout_s), row["timeout_s"]))


def _gate(row: dict, orch: Any, event: str, timeout_s: int | None = None) -> str | None:
    """Why this run may not happen, or None. Never raises. A reason in :data:`OFF_STATES`
    means the hook is not running here at all; any other is a failure."""
    try:
        off = _off_state(orch)
        if off is not None:
            return off
        if not admin_credential_configured():
            return "admin_credential_required"
        if not binding_current(row):
            return "changed_since_approval"
        # Kernel on or off: the durable approval queue must hold a person's acceptance of
        # this exact binding. A row that only hooks.json vouches for is not an owner hook.
        if not store.approval_verified(row, orch):
            return "not_approved"
        # Kernel on or off: this run must be the ``hook.exec`` the owner approved. It comes
        # after the approval check on purpose: a row nobody approved stays an off state, so
        # its guard flag cannot block tool calls.
        view = store.hook_exec_view(row, event=event, timeout=_limit(row, timeout_s))
        verdict = store.HOOK_EXEC_CONTRACT.evaluate(view)
        if not verdict.admissible:
            return f"contract_denied:{verdict.reason}"
        return _kernel_gate(view, orch)
    except Exception:  # noqa: BLE001 — a gate that fails, fails closed
        logger.warning("hook gate failed", exc_info=True)
        return "gate_unavailable"


def _kernel_gate(view: dict, orch: Any) -> str | None:
    from agents.core.kernel import Action, Verdict
    from agents.core.kernel.flags import kernel_enabled

    # The origin is "generated" on purpose: what runs is fixed by the owner's approval; the
    # turn's (possibly untrusted) data only reaches the hook as JSON on stdin. A guard must
    # run on exactly the turns that read untrusted content.
    action = Action(kind=store.HOOK_EXEC_KIND, agent="owner",
                    title=f"owner hook {view['hook_id']} on {view['event']}",
                    payload={"hook_id": view["hook_id"], "event": view["event"],
                             "argv_sha256": view["argv_sha256"],
                             "binding_sha256": view["binding_sha256"],
                             "approved_task_id": view["approved_task_id"],
                             "risk_tier": 3, "reversible": False},
                    origin="generated")
    if not kernel_enabled():
        return _floors_without_kernel(action, orch)
    kernel = kernel_for(orch)
    if kernel is None:
        return "governance_unavailable"
    decision = kernel(action, approval_check=store.receipt_matches)
    if decision.verdict is Verdict.GRANT:
        return None
    return "kernel_" + ("denied" if decision.verdict is Verdict.DENY else "queued")


def _floors_without_kernel(action: Any, orch: Any) -> str | None:
    """With the Action Kernel off, what it would have refused this ``hook.exec`` for, read
    directly (the kernel is not called, so there is no ``authorize:hook.exec`` audit row;
    the run's own ``hook.run`` row carries the reason). Each of these is a failure, as the
    kernel's refusal is: a guard blocks on it. The emergency stop was read before
    (:func:`_off_state`). Anything that cannot be read raises, and :func:`_gate` refuses."""
    from agents.core.kernel import plan_mode

    policy = getattr(getattr(orch, "autonomy", None), "policy", None) or getattr(orch, "autonomy_policy", None)
    if policy is None:
        return "governance_unavailable"
    planned = plan_mode.action_denial(action.kind, action.payload)
    if planned is not None:
        return "read_only_review" if planned.startswith(plan_mode.READ_ONLY_PREFIX) else "plan_mode"
    # The card is the owner's standing approval of this exact hook, so it holds in "ask";
    # "off" (everything waits) refuses it, and so does a mode this does not know.
    if policy.effective_mode(action.agent) not in ("auto", "ask"):
        return "approval_mode_off"
    # The receipt against the store as it is now: the row in hand may have been listed
    # before the hook was switched off, removed or changed.
    if store.receipt_matches(action, orch) is not True:
        return "receipt_mismatch"
    return None


# ── the payload ────────────────────────────────────────────────────────────────

def _jsonable(value: Any, depth: int = 0) -> Any:
    if depth > 12:
        return "…"
    if value is None or type(value) in (bool, int, float, str):
        return value
    if isinstance(value, dict):
        return {str(k): _jsonable(v, depth + 1) for k, v in list(value.items())[:500]}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v, depth + 1) for v in list(value)[:500]]
    return str(value)


def _masked_input(value: Any) -> Any:
    """A tool call's arguments for a hook's stdin: bounded before it is serialised (strings
    cut to :data:`INPUT_STRING_CHARS`, :data:`INPUT_TOTAL_CHARS` in all) and every string
    masked with the scanners the approval events use (secrets and catalogue identifiers)."""
    from agents.core.log_catalogue import CatalogueScanner
    from agents.core.security.scanner import SecretScanner

    secret, catalogue = SecretScanner(), CatalogueScanner()
    budget = [INPUT_TOTAL_CHARS]

    def walk(item: Any, depth: int) -> Any:
        if depth > 12:
            return "…"
        if item is None or type(item) in (bool, int, float):
            return item
        if isinstance(item, str):
            if budget[0] <= 0:
                return "…"
            cut = item[:min(INPUT_STRING_CHARS, budget[0])]
            budget[0] -= len(cut)
            masked = catalogue.redact(secret.redact(cut))
            return masked + ("…" if len(cut) < len(item) else "")
        if isinstance(item, dict):
            return {str(k)[:200]: walk(v, depth + 1) for k, v in list(item.items())[:500]}
        if isinstance(item, (list, tuple)):
            return [walk(v, depth + 1) for v in list(item)[:500]]
        return walk(str(item), depth)

    return walk(value, 0)


def shown_text(text: str) -> tuple[str, bool]:
    """*text* as a hook reads it (at most :data:`SHOWN_BYTES` as JSON, secrets masked like a tool
    call's arguments), and whether that is all of it as it is."""
    cut = text[:SHOWN_BYTES]
    while (size := len(json.dumps(cut, ensure_ascii=False).encode("utf-8", "surrogatepass"))) > SHOWN_BYTES:
        cut = cut[:len(cut) * SHOWN_BYTES // size]
    from agents.core.log_catalogue import CatalogueScanner
    from agents.core.security.scanner import SecretScanner

    masked = CatalogueScanner().redact(SecretScanner().redact(cut)).encode("utf-8", "replace").decode("utf-8")
    return masked + ("…" if len(cut) < len(text) else ""), masked == text


def build_stdin(row: dict, event: str, fields: dict) -> bytes:
    """The one JSON object a hook reads on stdin (the production and the test path)."""
    spec = store.EVENTS[event]
    extra = {k: _jsonable(v) for k, v in fields.items()
             if k in spec["fields"] and k not in ("tool_name", "tool_input", "session_id")}
    if (text := spec.get("text")) is not None:
        extra[text], extra[f"{text}_exact"] = shown_text(str(fields.get(text) or ""))
    body = {
        "hook_event_name": spec["hermes"] or event, "event": event,
        "tool_name": fields.get("tool_name"),
        "tool_input": _masked_input(fields.get("tool_input")) if event == "tool.before" else None,
        "session_id": str(fields.get("session_id") or ""),
        "cwd": str(store.run_dir()), "extra": extra,
        "nerva": {"hook_id": row["id"], "occurred_at": round(time.time(), 3), "guard": row["guard"]},
    }
    data = json.dumps(body, ensure_ascii=False, default=str, allow_nan=False).encode("utf-8")
    if len(data) > MAX_STDIN_BYTES and body["tool_input"] is not None:
        raw = json.dumps(body["tool_input"], sort_keys=True, default=str).encode("utf-8")
        body["tool_input"] = {"truncated": True, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        data = json.dumps(body, ensure_ascii=False, default=str, allow_nan=False).encode("utf-8")
    if len(data) > MAX_STDIN_BYTES:
        body["extra"] = {"truncated": True}
        data = json.dumps(body, ensure_ascii=False, default=str, allow_nan=False).encode("utf-8")
    return data


# ── the answer ─────────────────────────────────────────────────────────────────

def _written(text: str) -> str:
    """*text* as it can be stored: no control characters, and "?" for half of an emoji that a program cut."""
    return _CONTROL.sub(" ", text).encode("utf-8", "replace").decode("utf-8")


def _clean(text: Any, limit: int) -> str:
    return _written(str(text or ""))[:limit].strip()


def _redacted(text: str, limit: int) -> str:
    try:
        from agents.core.security.scanner import SecretScanner

        return _clean(SecretScanner().redact(text[:4 * limit]), limit)
    except Exception:  # noqa: BLE001 — an excerpt we cannot mask is not kept
        return ""


def evaluate(event: str, result: dict) -> dict:
    """What a run's result means: ``{"block", "message", "error", "ignored", "exit_code"}``, and for an
    event whose hooks may do more, ``handled`` (``message`` is the answer) and ``rewrite`` (the new
    text). ``error`` is a failure reason (fail closed for a guard, open otherwise)."""
    out = {"block": False, "handled": False, "rewrite": None, "message": None, "error": None, "ignored": None,
           "exit_code": result.get("exit_code")}
    if "exit_code" not in result:                      # refused before a process existed
        out["error"] = str(result.get("reason") or "spawn_failed")
        return out
    if result.get("reason") == "timeout":
        out["error"] = "timeout"
        return out
    code = result.get("exit_code")
    stdout = str(result.get("stdout") or "").strip()
    directive = None
    if stdout:
        if result.get("truncated"):
            out["error"] = "output_too_large"
        else:
            try:
                parsed = json.loads(stdout)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                directive = parsed
            else:
                out["error"] = "unparseable_stdout"
    if event not in store.BLOCKING_EVENTS:
        if directive:
            out["ignored"] = "observer_output"
        if code not in (0, None) and out["error"] is None:
            out["error"] = f"exit_{code}"
        return out
    verb = None
    if directive is not None:
        verb = str(directive.get("action") or directive.get("decision") or "").strip().lower() or None
    means = store.EVENTS[event]["verbs"].get(verb)
    if code == BLOCK_EXIT_CODE or means == store.BLOCK:
        message = None
        if directive is not None:
            message = directive.get("message") or directive.get("reason")
        if not message and code == BLOCK_EXIT_CODE:
            message = _redacted(str(result.get("stderr") or ""), MESSAGE_CHARS)
        out["block"] = True
        out["error"] = None
        out["message"] = _redacted(str(message or ""), MESSAGE_CHARS) or DEFAULT_BLOCK_MESSAGE
        return out
    if verb is not None and means is None:
        # allow / approve / ask / modify / anything this event has no use for.
        out["ignored"] = (verb if verb in ("allow", "approve", "ask", "modify", "continue", "handled", "rewrite")
                          else "unknown")
    if code not in (0, None) and out["error"] is None:
        out["error"] = f"exit_{code}"
    if out["error"] is not None or means is None:
        return out
    if means == store.HANDLED:
        said = str(directive.get("message") or directive.get("reason") or "")
        out.update(handled=True, message=_redacted(said, ANSWER_CHARS) + (" …" if len(said) > ANSWER_CHARS else ""))
        return out
    text = store.EVENTS[event]["text"]
    new = directive.get(text)
    if isinstance(new, str):
        out["rewrite"] = _written(new)
    else:
        out["error"] = f"rewrite_without_{text}"
    return out


# ── one run ────────────────────────────────────────────────────────────────────

def _slot(kind: bool | str) -> asyncio.Semaphore:
    """``tool.before`` (``True``) and observers (``False``) each have their own slots, so observers
    never make a tool call wait; and so do commands and messages, so a burst of messages
    makes neither a tool call nor a command wait."""
    loop = asyncio.get_running_loop()
    key = (id(loop), kind)
    if key not in _SLOTS:
        for stale in [k for k in _SLOTS if k[0] != id(loop)]:
            del _SLOTS[stale]
        _SLOTS[key] = asyncio.Semaphore(MAX_CONCURRENT)
    return _SLOTS[key]


async def _spawn(row: dict, stdin: bytes, timeout_s: int, orch: Any) -> dict:
    """Run the program in its own process group, and kill that whole group when its
    timeout passes, or when hooks are switched off, safe mode or the emergency stop comes on,
    or the hook itself is switched off or removed, while it runs."""
    job = asyncio.ensure_future(transport_for(timeout_s).run(
        list(row["argv"]), cwd=str(store.run_dir()), timeout=timeout_s, stdin_data=stdin,
        process_group=True))
    try:
        while True:
            done, _ = await asyncio.wait({job}, timeout=STOP_POLL_S)
            if done:
                return job.result()
            reason = _stop_reason(row, orch)
            if reason is not None:
                job.cancel()
                await asyncio.wait({job})
                return {"ok": False, "reason": reason, "exit_code": -1, "stopped": True}
    except asyncio.CancelledError:
        job.cancel()
        with contextlib.suppress(BaseException):
            await asyncio.wait({job})
        raise


def _receipt(row: dict) -> dict:
    """What the audit row of a run says about the ``hook.exec`` contract it was held to: the
    approval the hook names, the digest of everything that approval covered, the fingerprint
    of the argv, and whether the Action Kernel was on. For a run that was refused these are
    what the row claimed; ``outcome`` and ``reason`` say it was not accepted."""
    from agents.core.kernel.flags import kernel_enabled

    try:
        view = store.hook_exec_view(row, event=row["event"], timeout=row["timeout_s"])
        return {"contract": store.HOOK_EXEC_KIND, "kernel": "on" if kernel_enabled() else "off",
                **{k: view[k] for k in ("approved_task_id", "binding_sha256", "argv_sha256")}}
    except Exception:  # noqa: BLE001 — a row too damaged to describe is still audited
        logger.warning("hook receipt could not be described", exc_info=True)
        return {"contract": store.HOOK_EXEC_KIND, "receipt": "unreadable"}


def _record(orch: Any, row: dict, event: str, run: dict) -> None:
    entry = {"at": round(time.time(), 3), "hook": row["id"], "name": row.get("name") or "", "event": event,
             **{k: run.get(k) for k in ("outcome", "reason", "exit_code", "duration_ms", "blocked",
                                        "fail_open", "ignored", "tool", "test")},
             **{k: run[k] for k in ("about", "before_sha256", "after_sha256") if run.get(k)}}
    with _RUNS_LOCK:
        _RUNS.append(entry)
    store._audit(orch, f"hook:{row['id']}", "hook.run",
                 f"hook {row['id']} on {event}: {run.get('outcome')}"
                 + (f" ({run.get('reason')})" if run.get("reason") else ""),
                 {**{k: v for k, v in entry.items() if k != "at"}, **_receipt(row)})


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def recent_runs(limit: int = 50, hook: str | None = None) -> list[dict]:
    with _RUNS_LOCK:
        rows = [dict(r) for r in _RUNS if hook is None or r["hook"] == hook]
    return rows[-max(1, min(int(limit), RUN_LOG_SIZE)):]


async def run_hook(row: dict, event: str, fields: dict, *, orch: Any = None, test: bool = False,
                   timeout_s: int | None = None, accept: Callable[[str], str | None] | None = None) -> dict:
    """Run one hook once and say what it meant. Never raises; always audited. *accept* says why
    the caller cannot take a replaced text, or None; without it any is taken (a test run)."""
    orch = _orch(orch)
    started = time.monotonic()
    run: dict = {"outcome": "ok", "reason": None, "exit_code": None, "blocked": False, "fail_open": False,
                 "ignored": None, "tool": fields.get("tool_name") if event.startswith("tool.") else None,
                 "test": test, "message": None, "rewrite": None}
    if (text_field := store.EVENTS.get(event, {}).get("text")) is not None:
        run["about"] = str(fields.get(store.EVENTS[event]["matcher"]) or "")[:100]
    result: dict = {}
    try:
        refusal = _gate(row, orch, event, timeout_s)
        if refusal is not None:
            result = {"ok": False, "reason": refusal}
        else:
            stdin = build_stdin(row, event, fields)
            limit = _limit(row, timeout_s)
            async with _slot(event if text_field else event in store.BLOCKING_EVENTS):
                # It may have waited for its slot: what was switched off meanwhile starts nothing.
                stopped = _stop_reason(row, orch)
                result = ({"ok": False, "reason": stopped} if stopped is not None
                          else await _spawn(row, stdin, limit, orch))
    except asyncio.CancelledError:
        # The turn that waited for it was stopped, or the hub stops: its process is gone.
        run.update(outcome="stopped", reason="cancelled", duration_ms=int((time.monotonic() - started) * 1000))
        _record(orch, row, event, run)
        raise
    except Exception:  # noqa: BLE001 — a crash in here is a failed run, never the turn's
        logger.warning("hook run failed", exc_info=True)
        result = {"ok": False, "reason": "runner_error"}
    off = result.get("reason") if result.get("reason") in OFF_STATES else None
    meaning = evaluate(event, result) if off is None else {"block": False, "error": None, "ignored": None,
                                                           "exit_code": result.get("exit_code")}
    new = meaning.get("rewrite")
    if new is not None and new == str(fields.get(text_field) or ""):
        new = None                                      # nothing changed
    elif new is not None and accept is not None and (why := accept(new)) is not None:
        new, meaning["error"] = None, f"rewrite_{why}"
    run["exit_code"] = meaning["exit_code"]
    run["ignored"] = meaning["ignored"]
    if off is not None:
        # Hooks are off here (or this row is not an approved hook): nothing ran to the end
        # and nothing is blocked, not even by a guard.
        run.update(outcome="stopped" if result.get("stopped") else "skipped", reason=off)
    elif meaning["block"]:
        run.update(outcome="blocked", blocked=True, message=meaning["message"])
    elif meaning["error"] is not None:
        refused = "exit_code" not in result
        run.update(outcome="refused" if refused else ("timeout" if meaning["error"] == "timeout" else "failed"),
                   reason=meaning["error"])
        if event in store.BLOCKING_EVENTS:
            if row["guard"]:
                run.update(blocked=True, message=f"Owner hook {row.get('name') or row['id']} failed closed: "
                                                 f"{meaning['error']}")
            else:
                run["fail_open"] = True
    elif meaning.get("handled"):
        run.update(outcome="handled", message=meaning["message"])
    elif new is not None:
        run.update(outcome="rewritten", rewrite=new, before_sha256=_sha256(str(fields.get(text_field) or "")),
                   after_sha256=_sha256(new))
    run["duration_ms"] = int((time.monotonic() - started) * 1000)
    if test:
        run["stdout"] = _redacted(str(result.get("stdout") or ""), EXCERPT_CHARS * 4)
        run["stderr"] = _redacted(str(result.get("stderr") or ""), EXCERPT_CHARS * 4)
        run["stdin"] = json.loads(build_stdin(row, event, fields).decode("utf-8"))
    _record(orch, row, event, run)
    return run


# ── the entry points ───────────────────────────────────────────────────────────

def _remember_loop() -> None:
    with contextlib.suppress(RuntimeError):
        _STATE["loop"] = asyncio.get_running_loop()


async def before_tool(tool: str, args: Any, *, agent_id: str = "", session_id: str = "",
                      orch: Any = None) -> dict:
    """Run the active ``tool.before`` hooks for *tool*, in order, until one blocks.

    Returns ``{"blocked": bool, "message": str | None, "hook": id | None}``. This can only
    ever *add* a refusal: the call goes on to the approval queue and the kernel exactly as
    before when nothing blocked it."""
    _remember_loop()
    verdict = {"blocked": False, "message": None, "hook": None}
    try:
        rows = store.active_for("tool.before", tool, strict=True)
    except store.StoreUnreadable:
        # A guard the owner set up must not be lost to a corrupt file: fail closed.
        store._audit(_orch(orch), "hooks", "hook.store_unreadable",
                     f"the hook store cannot be read; tool call {tool} blocked", {"tool": str(tool)[:100]})
        return {"blocked": True, "hook": None,
                "message": "The owner hook store cannot be read, so its guards cannot run; "
                           "fix or remove <data>/hooks/hooks.json."}
    if not rows:
        return verdict
    fields = {"tool_name": str(tool), "tool_input": args if isinstance(args, dict) else {},
              "agent_id": str(agent_id or ""), "session_id": str(session_id or "")}
    started = time.monotonic()
    for row in rows:
        remaining = TOOL_BEFORE_BUDGET_S - (time.monotonic() - started)
        if remaining < 1:
            if row["guard"]:
                return {"blocked": True, "hook": row["id"],
                        "message": f"Owner hook {row.get('name') or row['id']} failed closed: hook_budget_exceeded"}
            _record(_orch(orch), row, "tool.before", {"outcome": "skipped", "reason": "hook_budget_exceeded",
                                                       "tool": str(tool), "blocked": False})
            continue
        run = await run_hook(row, "tool.before", fields, orch=orch, timeout_s=int(remaining))
        if run["blocked"]:
            return {"blocked": True, "message": run["message"], "hook": row["id"]}
    return verdict


def intent_log() -> Any:
    """The signed log of the hub these hooks run in, or None."""
    return getattr(_orch(), "intent_log", None)


async def before_stop(*, orch: Any = None, **fields: Any) -> dict:
    """Run the active ``verify.before_stop`` hooks, in order, until one holds the answer.

    Returns ``{"blocked", "message", "name", "runs"}``; ``runs`` has one entry for each hook
    that was started or refused (not for one that is off here), for the evidence ledger."""
    _remember_loop()
    event = "verify.before_stop"
    verdict: dict = {"blocked": False, "message": None, "name": None, "runs": []}
    try:
        rows = store.active_for(event, strict=True)
    except store.StoreUnreadable:
        store._audit(_orch(orch), "hooks", "hook.store_unreadable", "the hook store cannot be read; an answer was held", {})
        return {**verdict, "blocked": True, "name": "hook store",
                "message": "The owner hook store cannot be read, so its guards cannot run; "
                           "fix or remove <data>/hooks/hooks.json."}
    started = time.monotonic()
    for row in rows:
        name, remaining = row.get("name") or row["id"], TOOL_BEFORE_BUDGET_S - (time.monotonic() - started)
        if remaining < 1:
            run = {"outcome": "skipped", "reason": "hook_budget_exceeded", "blocked": row["guard"],
                   "message": f"Owner hook {name} failed closed: hook_budget_exceeded"}
            _record(_orch(orch), row, event, run)
        else:
            run = await run_hook(row, event, fields, orch=orch, timeout_s=int(remaining))
        if run.get("reason") not in OFF_STATES:
            verdict["runs"].append({"name": name, "command": store.command_line(row["argv"]),
                                    "held": run["outcome"] == "blocked",
                                    **{k: run.get(k) for k in ("outcome", "reason", "exit_code", "message")}})
        if run["blocked"]:
            return {**verdict, "blocked": True, "message": run["message"], "name": name}
    return verdict


async def decide(event: str, fields: dict, *, accept: Callable[[str], str | None] = lambda _text: "not_taken",
                 orch: Any = None) -> dict:
    """Run the active ``command.before`` or ``message.before`` hooks for *fields*, in order, until
    one stops it or answers for it. A hook reads the text as the ones before it left it.

    Returns ``{"verb", "message", "text", "hook", "name", "failed", "asked", "changed_by"}``: ``verb`` is
    :data:`store.BLOCK`, :data:`store.HANDLED`, or None (it goes on, with ``text``). ``failed`` says that
    nobody decided to stop it: a guard, or the list of hooks, could not do its work. ``asked`` is
    whether any hook was asked, which took time. *accept* says why a replaced text cannot be taken; a
    hook that did not read the whole text as it is (``<text>_exact``) can never replace it."""
    _remember_loop()
    spec = store.EVENTS[event]
    key = spec["text"]
    text = str(fields.get(key) or "")
    verdict: dict = {"verb": None, "message": None, "text": text, "hook": None, "name": None, "failed": False,
                     "asked": False, "changed_by": []}
    about = str(fields.get(spec["matcher"]) or "")
    try:
        rows = store.active_for(event, about, strict=True)
    except store.StoreUnreadable:
        if _off_state(_orch(orch)) is not None:
            return verdict
        store._audit(_orch(orch), "hooks", "hook.store_unreadable", f"the hook store cannot be read; {event} was stopped", {})
        return {**verdict, "verb": store.BLOCK, "failed": True, "name": "hook store",
                "message": "The owner hook store cannot be read, so its guards cannot run; "
                           "fix or remove <data>/hooks/hooks.json."}
    started = time.monotonic()
    for row in rows:
        name, remaining = row.get("name") or row["id"], DECIDE_BUDGET_S - (time.monotonic() - started)
        verdict["asked"] = True
        if remaining < 1:
            run = {"outcome": "skipped", "reason": "hook_budget_exceeded", "blocked": row["guard"], "about": about[:100],
                   "message": f"Owner hook {name} failed closed: hook_budget_exceeded"}
            _record(_orch(orch), row, event, run)
        else:
            exact = await asyncio.to_thread(shown_text, verdict["text"])
            run = await run_hook(row, event, {**fields, key: verdict["text"]}, orch=orch, timeout_s=int(remaining),
                                 accept=accept if exact[1] else lambda _text: "of_a_text_it_did_not_read_whole")
        if run["blocked"]:
            return {**verdict, "verb": store.BLOCK, "message": run["message"], "hook": row["id"], "name": name,
                    "failed": run["outcome"] != "blocked"}
        if run["outcome"] == "handled":
            return {**verdict, "verb": store.HANDLED, "message": run["message"], "hook": row["id"], "name": name}
        if run.get("rewrite") is not None:
            verdict.update(text=run["rewrite"], changed_by=[*verdict["changed_by"], name])
    return verdict


def observe(event: str, **fields: Any) -> int:
    """Hand an event to the active hooks that watch it, without waiting. Safe from any
    thread; never raises. Returns how many runs were scheduled.

    One program (the same command line, in however many hooks) is one subscriber: it is run
    for one event at a time, in the order the events happened, also across its hooks."""
    try:
        if event not in store.EVENTS or event in store.BLOCKING_EVENTS:
            return 0
        _remember_loop()
        rows = store.active_for(event, fields.get("tool_name"))
        if not rows:
            return 0
        clean = {k: v for k, v in fields.items() if k in store.EVENTS[event]["fields"]}
        for key, value in list(clean.items()):
            if isinstance(value, str):
                clean[key] = value[:200]
        loop = _STATE["loop"]
        if loop is None or loop.is_closed():
            _STATE["dropped"] += len(rows)
            return 0
        return sum(_LANES.put(store.command_line(row["argv"]), row["id"],
                              functools.partial(run_hook, row, event, dict(clean)), loop=loop) for row in rows)
    except Exception:  # noqa: BLE001 — observation never breaks what it observes
        logger.debug("hook observation failed", exc_info=True)
        return 0


def withdraw(ident: str) -> int:
    """The hook *ident* was switched off, removed or replaced: drop the events that wait for
    it. The run under way is not cancelled here: :func:`_spawn` sees that the hook is off,
    kills its process group and records the run as stopped."""
    gone = _LANES.cancel(ident, running=False)
    _LANES.forget_counts(ident)
    return gone


def backlog(ident: str) -> dict:
    """``waiting`` and ``dropped`` events of one hook since the hub started (or its last change)."""
    return _LANES.counts(ident)


async def drain(timeout: float | None = None) -> int:
    """Wait until no observer runs or waits (shutdown and tests); how many there were."""
    return await _LANES.drain(timeout)


async def aclose(grace: float) -> None:
    """The hub stops: observers under way get *grace* seconds, then their processes are killed."""
    await _LANES.aclose(grace)


def status() -> dict:
    from agents.core import safe_mode
    from agents.core.kernel.flags import kernel_enabled

    blockers = []
    if not store.hooks_switched_on():
        blockers.append("hooks_switched_off")
    if safe_mode.enabled():
        blockers.append("safe_mode")
    if not admin_credential_configured():
        blockers.append("admin_credential_required")
    return {"switched_on": store.hooks_switched_on(), "safe_mode": safe_mode.enabled(),
            "admin_credential": admin_credential_configured(), "kernel": kernel_enabled(),
            "ready": not blockers, "blockers": blockers, "max_timeout_s": store.max_timeout(),
            "dropped_observations": _STATE["dropped"] + _LANES.dropped}


__all__ = ["BLOCK_EXIT_CODE", "aclose", "backlog", "before_stop", "before_tool", "build_stdin", "decide", "drain", "evaluate", "intent_log", "observe",
           "recent_runs", "run_hook", "status", "withdraw"]
