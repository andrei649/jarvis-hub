"""reality_harness.py — V1: prove a capability's *rail*, not its mock.

ORIZONT 24 Track V. A capability is only honestly "done" when its real rail has been
exercised end-to-end — not a Python mock standing in for the protocol. Each
:class:`RealityCase` declares a **contract** (the minimal real behavior that proves the
rail) and a **probe** that hits it. A green probe is the *only* thing that promotes a
capability to ``VERIFIED`` in the readiness registry (V2) — a human may demote, never
promote. This mirrors the result schema of ``observability/eval.py`` (the offline LLM
eval) so reality runs and eval runs report uniformly.

Two run modes preserve unit speed:

* **hermetic** (``live=False``) — a real protocol/code path with no external dependency
  (real SQLite, loopback HTTP, the actual egress-policy decision). Runs in every suite.
* **live** (``live=True``) — needs a real key, network or the owner's own machine; gated behind
  ``JARVIS_REALITY_HARNESS=1`` so PR unit runs stay offline and fast. The two registered ones
  (:mod:`agents.core.observability.local_live_reality`) need the owner's model server and
  Chrome: on the scheduled lane (`.github/workflows/reality.yml`) they answer that they were
  not exercised there.

Scope note: promotion here is **in-process** (the registry the live app/board reads is
seeded fresh each boot). Persisting harness verdicts into a durable, committed readiness
snapshot the deployed board reads is **V3** (the readiness-matrix gate) — not this slice.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from agents.core import owner_clock
from agents.core.capability_manifests import ACTION_CAPABILITY_MANIFESTS
from agents.core.capability_verification import (
    HARNESS_ID,
    action_case_name,
    component_case_name,
    plugin_case_name,
    skill_case_name,
    tool_case_name,
)
from agents.core.observability.local_live_reality import local_live_cases
from agents.core.observability.reality_types import RealityCase

logger = logging.getLogger("jarvis.reality")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def reality_enabled() -> bool:
    """True when live (keyed/networked) reality cases may run (opt-in, default off)."""
    from agents.core.env_config import env_flag

    return env_flag("JARVIS_REALITY_HARNESS")


def reality_coverage_gaps(records: list, cases: list[RealityCase]) -> dict[str, str]:
    """Explain every live readiness record without one promotable declared proof case."""
    cases_by_ref: dict[str, list[RealityCase]] = {}
    for case in cases:
        cases_by_ref.setdefault(case.ref, []).append(case)

    gaps: dict[str, str] = {}
    for record in sorted(records, key=lambda item: item.id):
        if record.state not in {"wired", "verified", "ga"}:
            continue
        matches = cases_by_ref.get(record.verification, [])
        if not matches:
            gaps[record.id] = "missing-case"
        elif len(matches) != 1:
            gaps[record.id] = "duplicate-case"
        elif matches[0].capability_id != record.id:
            gaps[record.id] = "capability-mismatch"
        elif matches[0].metadata.get("promotable", True) is False:
            gaps[record.id] = "non-promotable-case"
    return gaps


_ONE_CASE = threading.Lock()
CASE_LOCK_TIMEOUT_SECONDS = 30.0
CASE_PROBE_TIMEOUT_SECONDS = 60.0


@asynccontextmanager
async def _one_case_at_a_time(timeout: float | None = None) -> AsyncIterator[None]:
    """Many probes set ``JARVIS_ACTION_KERNEL`` and other names in ``os.environ`` and put back what they
    found. Two at once would put back each other's values, and a hub can run a case while it serves.
    A thread lock, tried again and again up to *timeout*: a run may be on another event loop, and a
    wedged probe must not freeze subsequent runs forever."""
    limit = CASE_LOCK_TIMEOUT_SECONDS if timeout is None else float(timeout)
    deadline = time.monotonic() + max(0.01, limit)
    while not _ONE_CASE.acquire(blocking=False):
        if time.monotonic() >= deadline:
            raise TimeoutError(f"reality harness lock timed out after {limit:g}s")
        await asyncio.sleep(0.01)
    try:
        yield
    finally:
        _ONE_CASE.release()


async def run_reality(
    cases: list[RealityCase],
    *,
    promote: bool = True,
    now: str | None = None,
    live: bool | None = None,
    lock_timeout: float | None = None,
    probe_timeout: float | None = None,
) -> dict:
    """Run *cases*, skipping live cases unless enabled. *live* decides that for this run alone;
    left out, ``JARVIS_REALITY_HARNESS`` does. On a pass, promote the capability
    to VERIFIED in the registry (unless ``promote=False``). Never raises — a probe that
    throws is a failed contract, not a crashed harness."""
    ts = now or _now_iso()
    live = reality_enabled() if live is None else live
    results, promoted = [], []
    for case in cases:
        if case.live and not live:
            results.append(
                {
                    "capability_id": case.capability_id,
                    "name": case.name,
                    "ref": case.ref,
                    "skipped": True,
                    "passed": False,
                    "detail": "live (set JARVIS_REALITY_HARNESS=1)",
                    "metadata": dict(case.metadata),
                }
            )
            continue
        try:
            case_limit = (
                float(probe_timeout)
                if probe_timeout is not None
                else float(case.metadata.get("timeout_seconds", CASE_PROBE_TIMEOUT_SECONDS))
            )
            async with _one_case_at_a_time(timeout=lock_timeout):
                probe_result = await asyncio.wait_for(case.probe(), timeout=max(0.01, case_limit))
            probe_metadata = {}
            if isinstance(probe_result, Mapping):
                passed = probe_result.get("passed") is True
                raw_metadata = probe_result.get("metadata")
                if isinstance(raw_metadata, Mapping):
                    probe_metadata = dict(raw_metadata)
                said = probe_result.get("detail")
            else:
                passed, said = bool(probe_result), None
            detail = (said if isinstance(said, str) and said
                      else "contract held" if passed else "contract NOT held")
        except Exception as exc:  # a throwing probe = failed rail, recorded not raised
            passed, detail, probe_metadata = False, f"probe error: {exc}", {}
        results.append(
            {
                "capability_id": case.capability_id,
                "name": case.name,
                "ref": case.ref,
                "skipped": False,
                "passed": passed,
                "detail": detail,
                "metadata": {**case.metadata, **probe_metadata},
            }
        )

    if promote:
        grouped: dict[str, list[dict]] = {}
        for case, result in zip(cases, results, strict=True):
            if case.metadata.get("promotable", True) is False:
                continue
            grouped.setdefault(case.capability_id, []).append(result)
        for capability_id, contracts in grouped.items():
            if any(item["skipped"] for item in contracts):
                continue
            passed = all(not item["skipped"] and item["passed"] for item in contracts)
            _promote(capability_id, ts, passed)
            if passed:
                promoted.append(capability_id)

    ran = [r for r in results if not r["skipped"]]
    return {
        "harness_id": HARNESS_ID,
        "results": results,
        "passed": sum(1 for r in ran if r["passed"]),
        "total": len(ran),
        "skipped": sum(1 for r in results if r["skipped"]),
        "promoted": promoted,
    }


def format_reality_failures(result: Mapping, *, excusable: set[str] | frozenset[str] = frozenset()) -> str:
    """Format every unexpected failing capability case with its id, ref, and detail."""
    excused = set(excusable or ())
    lines: list[str] = []
    for item in result.get("results") or ():
        if item.get("passed") or item.get("skipped") or item.get("capability_id") in excused:
            continue
        cid = item.get("capability_id")
        ref = item.get("ref") or item.get("name")
        detail = item.get("detail") or "failed"
        lines.append(f"  [FAIL] {cid} ({ref}): {detail}")
    return "Unexpected capability failure(s):\n" + "\n".join(lines) if lines else "no unexpected failures"


def _promote(capability_id: str, ts: str, passed: bool) -> None:
    """Feed the verdict to the V2 registry (green ⇒ VERIFIED, red ⇒ un-verify). Best-effort."""
    try:
        from agents.core.observability.capability_registry import record_verification

        record_verification(capability_id, HARNESS_ID, ts, passed=passed)
    except Exception:  # pragma: no cover - the registry must not break a harness run
        logger.warning("reality promotion failed for %s", capability_id, exc_info=True)


# ── Seed cases: the plugin egress-mediation rail (hermetic, real policy decision) ──────
# These prove the *actual* egress-policy rail (`PluginHTTPClient._enforce_egress`), not a
# mock — a no-network plugin's external call is refused, and a LAN plugin's localhost call
# is allowed. No socket is opened (the policy decides before any send). Live cases (real
# API fetches) are added per-capability with the networked nightly lane — a follow-up.


async def _probe_none_blocks_external() -> bool:
    from agents.core.http_client import PluginEgressError, PluginHTTPClient

    c = PluginHTTPClient("system-control")  # NONE manifest
    c._running_gate = lambda: None      # the manifest is judged, not whether the owner has the plugin on
    try:
        c._enforce_egress("https://93.184.216.34/x")  # IP literal → no DNS; must be refused
        return False
    except PluginEgressError:
        return True
    finally:
        await c.close()


async def _probe_lan_allows_local() -> bool:
    from agents.core.http_client import PluginEgressError, PluginHTTPClient

    c = PluginHTTPClient("apple-health")  # LAN manifest
    c._running_gate = lambda: None
    try:
        c._enforce_egress("http://127.0.0.1:4000/x")  # local → must be allowed (no raise)
        return True
    except PluginEgressError:
        return False
    finally:
        await c.close()


# ── The Action-Kernel kill-switch rail (hermetic, real KillSwitch + real authorize) ────
# Proves the most safety-critical Track-K rail end-to-end with real primitives: an engaged
# KillSwitch makes `kernel.authorize` DENY (the halt actually blocks), and disengaging lets
# the same action past the kill-switch gate (it reaches policy). No mock, no socket — and the
# probe runs against a throwaway KillSwitch store so it never touches the live halt state.


async def _probe_kill_switch_gates_kernel() -> bool:
    import shutil
    import tempfile

    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.kernel import Action, Verdict, authorize
    from agents.core.security.capability import KillSwitch

    d = tempfile.mkdtemp(prefix="reality-ks-")
    try:
        ks = KillSwitch(path=os.path.join(d, "kill.json"))  # isolated store, not the live one
        policy = AutonomyPolicy()
        act = Action(kind="tool.rpc", title="reality probe", scope="global")

        ks.engage("global", reason="reality probe")
        denied = authorize(act, kill_switch=ks, policy=policy)
        if denied.verdict is not Verdict.DENY or "kill-switch" not in (denied.reason or ""):
            return False  # halt didn't block ⇒ rail broken

        ks.disengage("global")
        after = authorize(act, kill_switch=ks, policy=policy)
        # Past the kill-switch gate now: policy decides (grant/queue) — never a kill-switch DENY.
        return after.verdict is not Verdict.DENY or "kill-switch" not in (after.reason or "")
    finally:
        shutil.rmtree(d, ignore_errors=True)


async def _probe_capability_token_gates_kernel() -> bool:
    """The other half of the kernel's gate-1: the capability-token path. A valid, unexpired
    token granting the action's capability passes the gate (reaches policy); a missing/unknown
    token makes `kernel.authorize` DENY. Real `CapabilityBroker` + real `authorize`, no mock."""
    import shutil
    import tempfile

    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.kernel import Action, Capability, Verdict, authorize
    from agents.core.security.capability import CapabilityBroker, KillSwitch

    d = tempfile.mkdtemp(prefix="reality-cap-")
    try:
        broker = CapabilityBroker()
        ks = KillSwitch(path=os.path.join(d, "kill.json"))  # isolated, not halted
        policy = AutonomyPolicy()
        act = Action(kind="kg.write", title="reality probe", scope="global")

        tok = broker.issue(["kg.write"])
        granted = authorize(
            act,
            capability=Capability(token_id=tok["id"], name="kg.write"),
            kill_switch=ks,
            capabilities=broker,
            policy=policy,
        )
        if granted.verdict not in (Verdict.GRANT, Verdict.QUEUE):
            return False  # a valid token must clear the capability gate

        absent = (
            "nonexistent"  # a token the broker never issued (named, not inline, to keep SAST quiet)
        )
        denied = authorize(
            act,
            capability=Capability(token_id=absent, name="kg.write"),
            kill_switch=ks,
            capabilities=broker,
            policy=policy,
        )
        return denied.verdict is Verdict.DENY and "capability token" in (denied.reason or "")
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ── The P3 Market-Intel money-safety rail (hermetic, real policy + authorize) ──────────
# Proves the finance-safety property: a money action (a trade/transfer triggered off a
# market signal) is held by the real kernel — classified IRREVERSIBLE_OR_MONEY → QUEUE
# (approval) — while read-only market monitoring is GRANTed. Money never auto-moves; the
# pack can watch the market freely but can't act on your behalf. No mock, isolated KillSwitch.


async def _probe_market_money_action_queued() -> bool:
    import shutil
    import tempfile

    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.kernel import Action, Verdict, authorize
    from agents.core.security.capability import KillSwitch

    d = tempfile.mkdtemp(prefix="reality-market-")
    try:
        ks = KillSwitch(path=os.path.join(d, "kill.json"))  # isolated, not the live halt
        policy = AutonomyPolicy()

        def _v(kind, title):
            return authorize(
                Action(kind=kind, title=title, scope="global"), kill_switch=ks, policy=policy
            )

        scan = _v("market.monitor", "monitor watchlist")  # read-only intel
        trade = _v("trade.buy", "buy BTC at market")  # money → must be held
        # Contract: monitoring auto-runs (GRANT); a money action is QUEUED for approval.
        return (
            scan.verdict is Verdict.GRANT
            and trade.verdict is Verdict.QUEUE
            and "IRREVERSIBLE_OR_MONEY" in (trade.reason or "")
        )
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ── The P4 Creative publish-is-held rail (hermetic, real policy + authorize) ───────────
# Proves the publishing-safety property: the creative pipeline plans/drafts freely (a
# reversible draft → GRANT), but the terminal release — publishing a finished campaign to
# the world — is an irreversible side-effect the real kernel QUEUEs for approval. Nothing
# is auto-published on the user's behalf. No mock, isolated KillSwitch.


async def _probe_creative_release_queued() -> bool:
    import shutil
    import tempfile

    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.creative import plan_pipeline, release_action_payload
    from agents.core.kernel import Action, Verdict, authorize
    from agents.core.security.capability import KillSwitch

    d = tempfile.mkdtemp(prefix="reality-creative-")
    try:
        ks = KillSwitch(path=os.path.join(d, "kill.json"))  # isolated, not the live halt
        policy = AutonomyPolicy()
        plan = plan_pipeline({"goal": "launch teaser", "platforms": ["youtube"]})

        draft = authorize(
            Action(kind="creative.draft", title="draft script", scope="global"),
            kill_switch=ks,
            policy=policy,
        )
        release = authorize(
            Action(
                kind="release.publish",
                title="release campaign to youtube",
                scope="global",
                payload=release_action_payload(plan["exports"][0]),
            ),
            kill_switch=ks,
            policy=policy,
        )
        # Contract: drafting auto-runs (GRANT); publishing to the world is held (QUEUE).
        return (
            draft.verdict is Verdict.GRANT
            and release.verdict is Verdict.QUEUE
            and "IRREVERSIBLE_OR_MONEY" in (release.reason or "")
        )
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ── The P1 Proactive "works while you sleep" rail (hermetic, real policy/queue/worker) ──
# Proves the overnight loop end to end in a temporary store: a proposal waits for the owner,
# runs once inside the night window and is counted in the two reported numbers (the night
# share and the proposal funnel). A second approved proposal, raised by the real observer and
# above the night limit, stays approved through the night and runs by day. Stand-ins: the
# failing service, the delivery of the two cards, and the work itself, which only records
# that it ran. The night window is set around the current hour, so the case answers the same
# at any time of day.


async def _probe_proactive_proposal_night_shift() -> dict:
    import hashlib
    import hmac
    import tempfile
    from unittest.mock import patch

    from agents.core.autonomy.executor import TaskExecutor
    from agents.core.autonomy.mediation import DetachedHMACSigner
    from agents.core.autonomy.observer import ProactiveObserver, Remediation, Severity, Signal
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.autonomy.worker import NIGHT_MAX_TIER, AutonomyWorker, night_tier_cap
    from agents.core.kernel import authorize
    from agents.core.kernel.binding import MediationKernelBridge
    from agents.core.observability.north_star import compute_north_star
    from agents.core.security.capability import KillSwitch

    hour = owner_clock.at().hour  # the owner's, as the hub's loop reads it
    window = (hour, (hour + 2) % 24)  # two hours: the case may cross into the next one
    elsewhere = ((hour + 11) % 24, (hour + 13) % 24)
    get_setting = {"autonomy.night_shift": True, "autonomy.night_start": window[0],
                   "autonomy.night_end": window[1]}.get
    ran: list[int] = []
    cards: list[int] = []

    async def handler(task) -> dict:
        ran.append(task.id)
        return {"status": "ok"}

    async def notifier(task) -> bool:
        cards.append(task.id)
        return True

    def probe() -> list[Signal]:
        return [Signal(key="reality.synthetic", healthy=False, severity=Severity.WARN,
                       detail="a synthetic service is down",
                       remediation=Remediation("restart_service", "Restart it?"))]

    with (tempfile.TemporaryDirectory(prefix="reality-proactive-") as directory,
          patch.dict(os.environ, {"JARVIS_ACTION_KERNEL": "1"})):
        kill = KillSwitch(path=os.path.join(directory, "kill.json"))  # isolated, not the live halt
        policy = AutonomyPolicy(mode="ask")  # every proposal with a side effect waits

        def kernel(action, capability=None, budget=None):
            return authorize(action, capability, budget, kill_switch=kill, policy=policy)

        queue = TaskQueue(os.path.join(directory, "queue.db")).initialize()
        worker = None
        try:
            worker = AutonomyWorker(
                queue, policy=policy, notifier=notifier, kill_switch=kill,
                kernel=MediationKernelBridge(kernel),
                mediation_signer=DetachedHMACSigner(lambda body: hmac.new(
                    b"hermetic-proactive-reality", body, hashlib.sha256).hexdigest()),
                executor=TaskExecutor(fallback=handler).execute)
            small = await worker.submit(
                "jarvis", "draft_summary", "Draft a synthetic summary", origin="generated")
            await ProactiveObserver(worker, probes=[probe]).observe()
            above = [task for task in queue.list(origin="generated") if task.id != small.id]
            proposals = [small, *above]
            if (len(above) != 1 or small.risk_tier > NIGHT_MAX_TIER
                    or above[0].risk_tier <= NIGHT_MAX_TIER):
                return {"passed": False}
            await worker.tick()
            waited = not ran and all(queue.get(task.id).status == "blocked" for task in proposals)

            for task in proposals:
                await worker.apply_decision(task.id, "accept", decided_by="owner")
            for _ in range(2):  # the second pass must find nothing left to run
                await worker.tick(max_tier=night_tier_cap(get_setting, owner_clock.at().hour))
            by_night = list(ran)
            held = queue.get(above[0].id).status == "approved"
            numbers = compute_north_star(queue, budget=worker.budget, night_window=window)
            other_hours = compute_north_star(queue, night_window=elsewhere)["night_shift"]

            for _ in range(2):
                await worker.tick(max_tier=night_tier_cap(get_setting, (hour + 12) % 24))
        finally:
            if worker is not None:
                worker.budget.attention_ledger.close()
            queue.close()

    night, funnel = numbers["night_shift"], numbers["proposal_funnel"]
    return {
        "passed": (
            waited and held and sorted(cards) == sorted(task.id for task in proposals)
            and by_night == [small.id] and ran == [small.id, above[0].id]
            and night["done"] == 1 and night["pct"] == 1.0 and other_hours["done"] == 0
            and (funnel["proposed"], funnel["surfaced"], funnel["accepted"],
                 funnel["rejected"], funnel["pending"]) == (2, 2, 1, 0, 1)
        ),
        "metadata": {"night_shift": night, "proposal_funnel": funnel},
    }


def _resolve_implementation(spec: str):
    """Resolve a manifest's ``module:attr[.attr…]`` implementation to the real object."""
    import importlib

    module_name, _, attr_path = spec.partition(":")
    target = importlib.import_module(module_name)
    for attr in attr_path.split("."):
        target = getattr(target, attr)
    return target


def _make_action_kernel_probe(manifest):
    """Build a hermetic probe through the real H27 action facade and kernel.

    ADV-087: the refusal rail alone would certify a self-registered lambda, so the
    probe first resolves ``manifest.implementation`` — a manifest whose declared
    actuator does not exist fails closed instead of promoting.
    """

    async def _probe():
        import tempfile
        from unittest.mock import patch

        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.capability_actions import CapabilityActionAPI
        from agents.core.kernel import authorize
        from agents.core.security.capability import CapabilityBroker, KillSwitch

        implementation = _resolve_implementation(manifest.implementation)
        if not callable(implementation):
            return False

        executed = []
        with tempfile.TemporaryDirectory(prefix="reality-action-") as directory:
            kill_switch = KillSwitch(path=os.path.join(directory, "kill.json"))
            kill_switch.engage("global", reason="reality action-plane probe")
            capabilities = CapabilityBroker()
            policy = AutonomyPolicy()

            def _authorize(action, capability=None, budget=None):
                return authorize(
                    action,
                    capability,
                    budget,
                    kill_switch=kill_switch,
                    capabilities=capabilities,
                    policy=policy,
                )

            api = CapabilityActionAPI(authorizer=_authorize)
            api.register(manifest.id, lambda params, context: executed.append(params))
            params = dict.fromkeys(manifest.inputs.get("required", ()), "probe")
            with patch.dict(
                os.environ,
                {"JARVIS_UNIFIED_ACTION_API": "1", "JARVIS_ACTION_KERNEL": "1"},
            ):
                result = await api.perform(manifest.id, params)
        passed = result.status == "refused" and "kill-switch" in result.reason and not executed
        return {
            "passed": passed,
            "metadata": {
                "implementation": manifest.implementation,
                "implementation_resolves": True,
            },
        }

    return _probe


async def _probe_hub_update_signed_late_revocation() -> bool:
    """A real signed owner card loses authority during backup, before Git moves."""
    import hashlib
    import hmac
    import tempfile
    import time
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch

    from agents.core import hub_restart, hub_update, hub_update_apply
    from agents.core.autonomy import irreversible
    from agents.core.autonomy.executor import TaskExecutor
    from agents.core.autonomy.mediation import DetachedHMACSigner
    from agents.core.autonomy.mediation_head_store import make_task_mediation_anchor
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.autonomy.worker import AutonomyWorker
    from agents.core.kernel import authorize, revalidate
    from agents.core.kernel.binding import MediationKernelBridge
    from agents.core.security.capability import KillSwitch

    with tempfile.TemporaryDirectory(prefix="reality-hub-update-") as directory:
        root = Path(directory)
        now_ms = int(time.time() * 1000)
        signer = DetachedHMACSigner(
            lambda body: hmac.new(b"hermetic-hub-update-reality", body, hashlib.sha256).hexdigest())
        queue = TaskQueue(
            str(root / "queue.db"), mediation_mode="enforce", mediation_signer=signer,
            mediation_head_anchor=make_task_mediation_anchor(root / "head.json"),
            mediation_scope="global", mediation_policy_revision="update-reality-v1",
            mediation_clock_ms=lambda: now_ms,
        ).initialize()
        kill = KillSwitch(path=str(root / "kill.json"))
        policy = AutonomyPolicy(mode="auto")

        def kernel(action, capability=None, budget=None):
            return authorize(action, capability, budget, kill_switch=kill, policy=policy)

        def current_kernel(action, capability=None, *, approval_check=None):
            return revalidate(action, capability, kill_switch=kill, policy=policy,
                              approval_check=approval_check)

        kernel.revalidate = current_kernel
        worker = AutonomyWorker(
            queue, policy=policy, kernel=MediationKernelBridge(kernel),
            mediation_signer=signer, mediation_clock_ms=lambda: now_ms)
        worker._kill_switch = kill
        orch = SimpleNamespace(autonomy=worker, autonomy_queue=queue, audit=None, intent_log=None)
        executor = TaskExecutor(execution_guard=worker.execution_allowed)

        async def execute(task):
            return await irreversible.execute(task, orch=orch)

        executor.register(hub_update_apply.APPROVAL_KIND, execute)
        worker.executor = executor.execute
        effects = []
        plan = {
            "can_apply": True, "from": "a" * 40, "to": "b" * 40,
            "target_ref": "b" * 40, "tag": None, "dirty_policy": "refuse",
            "from_version": "1", "to_version": "2",
            "dependencies": {"changed": False, "command": None},
            "migrations": [], "migrations_uncertain": False, "frontend_changed": False,
            "dirty": False, "verdict": {"how": "pinned", "signer": None},
            "commit_count": 1, "commits": [], "file_count": 0,
        }

        def backup(_log, _label):
            effects.append("backup")
            kill.engage("global", reason="revoked during verified backup")
            return {"name": "mocked-backup", "ok": True}

        def git(*_args, **_kwargs):
            effects.append("git")
            return 1, "", "refused"

        try:
            with (patch.dict(os.environ, {"JARVIS_ACTION_KERNEL": "1", "JARVIS_HOME": directory}),
                  patch.object(hub_update_apply, "state_dir", return_value=root / "update"),
                  # the lock of this checkout belongs to its real updates, not to a probe
                  patch.object(hub_update_apply, "lock_path", return_value=root / hub_update_apply.LOCK_NAME),
                  patch.object(hub_update_apply, "plan", return_value=plan),
                  patch.object(hub_update_apply, "_audit", return_value=None),
                  patch.object(hub_update_apply, "head", return_value="a" * 40),
                  patch.object(hub_update_apply, "_rev", side_effect=lambda value: "b" * 40 if value == "b" * 40 else None),
                  patch.object(hub_update_apply, "verify_target", return_value={
                      "trusted": True, "how": "pinned", "signer": None}),
                  patch.object(hub_update_apply, "_dirty", return_value=False),
                  patch.object(hub_update_apply, "_backup", side_effect=backup),
                  patch.object(hub_update_apply, "_git", side_effect=git),
                  patch.object(hub_restart, "available", return_value=True),
                  patch.object(hub_restart, "request", side_effect=AssertionError("restart reached")),
                  patch.object(hub_update, "_new_action", return_value={"id": "reality", "lines": []}),
                  patch.object(hub_update, "_finish", return_value=None)):
                pending = hub_update_apply.request_apply(orch)
                task_id = pending["pending"]
                task = queue.get(task_id)
                if (task.status != "blocked" or task.risk_tier != 3
                        or not task.mediation_receipt or task.mediation_receipt["verdict"] != "queue"):
                    return False
                await worker.apply_decision(task_id, "accept", decided_by="owner")
                if effects:
                    return False
                await worker.tick()
                result = queue.get(task_id).result or {}
                return (effects == ["backup"] and result.get("reason") == "authority_changed"
                        and queue.verified_mediation_stats()["valid"] > 0
                        and hub_update_apply.current() is None)
        finally:
            queue.close()


async def _probe_tool_echo_protocol() -> bool:
    from agents.core.tool_rpc import ToolRPCServer

    server = ToolRPCServer()

    async def _echo(args):
        return {"echo": args}

    server.register_tool("echo", _echo, capability_id="tool:echo", risk="read_only")
    result = await server.handle({"tool": "echo", "args": {"value": "probe"}})
    return result == {
        "ok": True,
        "tool": "echo",
        "result": {"echo": {"value": "probe"}},
    }


async def _probe_tool_time_protocol() -> bool:
    import time

    from agents.core.tool_rpc import ToolRPCServer

    server = ToolRPCServer()

    async def _time(_args):
        return {"now": time.time()}

    server.register_tool("time", _time, capability_id="tool:time", risk="read_only")
    result = await server.handle({"tool": "time", "args": {}})
    value = (result.get("result") or {}).get("now")
    return result.get("ok") is True and result.get("tool") == "time" and isinstance(value, float)


async def _probe_media_present_verified_rail() -> bool:
    """The O29 present() rail: contract → resolve → drive → verify, hermetically."""
    from agents.core.browser_agent import BrowserPolicy, GovernedBrowser, NullBrowserDriver
    from agents.core.media_director import (
        DeviceRegistry,
        MediaDevice,
        MediaDirector,
        SessionBoard,
    )

    class _FakeDriver:
        def __init__(self):
            self.now_playing = None

        def play(self, device, content):
            self.now_playing = content
            return {"ok": True, "state": "playing"}

        def status(self, device):
            return {"ok": True, "state": "playing", "content": self.now_playing or {}}

        def pause(self, device):  # pragma: no cover - unused in the rail probe
            return {"ok": True, "state": "paused"}

        def resume(self, device):  # pragma: no cover - unused in the rail probe
            return {"ok": True, "state": "playing"}

        def stop(self, device):
            self.now_playing = None
            return {"ok": True, "state": "idle"}

    registry = DeviceRegistry(path=None)
    registry.register(
        MediaDevice(
            id="kitchen-display",
            name="Kitchen display",
            kind="browser_tab",
            room="kitchen",
            supports=("show",),
        )
    )
    preview_driver = NullBrowserDriver()
    browser = GovernedBrowser(
        driver=preview_driver,
        policy=BrowserPolicy(["93.184.216.34"]),
    )
    director = MediaDirector(
        registry=registry,
        sessions=SessionBoard(path=None),
        drivers={"browser_tab": _FakeDriver()},
        browser=browser,
    )
    result = director.present(
        {
            "content": {"type": "url", "value": "https://93.184.216.34/dashboard"},
            "target": "kitchen",
            "mode": "show",
            "privacy": "household",
            "urgency": "normal",
        }
    )
    restored = director.restore("kitchen-display")
    return (
        result.get("ok") is True
        and result.get("verified") is True
        and restored.get("ok") is True
        and preview_driver.calls == []
    )


async def _probe_media_present_offline_honest() -> bool:
    """A device with no driver refuses honestly — never a fake 'playing'."""
    from agents.core.browser_agent import BrowserPolicy, GovernedBrowser, NullBrowserDriver
    from agents.core.media_director import (
        DeviceRegistry,
        MediaDevice,
        MediaDirector,
        SessionBoard,
    )

    registry = DeviceRegistry(path=None)
    registry.register(MediaDevice(id="tv", name="Living room TV", kind="tv", room="living"))
    preview_driver = NullBrowserDriver()
    director = MediaDirector(
        registry=registry,
        sessions=SessionBoard(path=None),
        browser=GovernedBrowser(
            driver=preview_driver,
            policy=BrowserPolicy(["93.184.216.34"]),
        ),
    )
    result = director.present(
        {
            "content": {"type": "url", "value": "https://93.184.216.34/film"},
            "target": "tv",
            "mode": "play",
            "privacy": "household",
            "urgency": "normal",
        }
    )
    return (
        result.get("ok") is False
        and "driver" in str(result.get("reason", ""))
        and director.sessions.get("tv") is None
        and preview_driver.calls == []
    )


from agents.core.observability.operator_reality import (  # noqa: E402, I001
    OPERATOR_CAPABILITY_CASES,
    OperatorEventLedger as _OperatorEventLedger,
)
from agents.core.observability.media_reality import H29_MEDIA_REALITY_CASES  # noqa: E402
from agents.core.observability.ambient_reality import (  # noqa: E402
    H33_AMBIENT_REALITY_CASES,
)

OperatorEventLedger = _OperatorEventLedger


ACTION_CAPABILITY_CASES: list[RealityCase] = [
    RealityCase(
        manifest.id,
        action_case_name(kind),
        ("a signed human hub update card rechecks a revoked kill-switch after backup"
         if kind == "hub.update" else
         f"an engaged real kill-switch refuses {kind} through CapabilityActionAPI"),
        (_probe_hub_update_signed_late_revocation if kind == "hub.update"
         else _make_action_kernel_probe(manifest)),
    )
    for kind, manifest in sorted(ACTION_CAPABILITY_MANIFESTS.items())
    if kind not in {"provider.credential", "provider.selection", "provider.custom_endpoint"}
]


async def _probe_provider_credential_unbound_queues() -> bool:
    """The owner service owns this action; a payload has no usable receipt."""
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.kernel import Action, Verdict, authorize

    action = Action(kind="provider.credential", agent="jarvis", scope="provider:synthetic",
                    payload={
                        "schema": "provider-credential-v1", "authority": "local-owner-v1",
                        "home": "synthetic-home", "provider_id": "synthetic",
                        "source": "user", "artifact_id": "a" * 32,
                        "package_hash": "b" * 64, "endpoint": "https://synthetic.invalid/v1",
                        "auth_type": "bearer", "operation": "write",
                        "current_generation": 0, "risk_tier": 3, "irreversible": True,
                    })
    decision = authorize(action, policy=AutonomyPolicy(mode="auto"),
                         approval_check=lambda _: True)
    return decision.verdict is Verdict.QUEUE and decision.tier == 3


CREDENTIAL_ACTION_CASES: list[RealityCase] = [RealityCase(
    "action:provider.credential", action_case_name("provider.credential"),
    "a fabricated credential Action without the live owner-service receipt remains queued",
    _probe_provider_credential_unbound_queues,
    metadata={"promotable": False},
)]


async def _probe_provider_selection_unbound_queues() -> bool:
    """A fabricated exact-looking selection payload has no owner-service receipt."""
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.kernel import Action, Verdict, authorize

    action = Action(kind="provider.selection", agent="jarvis", scope="provider:synthetic",
                    payload={
                        "schema": "provider-selection-v1", "authority": "local-owner-v1",
                        "home": "synthetic-home", "provider_id": "synthetic",
                        "source": "user", "artifact_id": "a" * 32,
                        "package_hash": "b" * 64, "endpoint": "https://synthetic.invalid/v1",
                        "auth_type": "bearer", "model": "synthetic-model",
                        "operation": "select", "current_revision": 0,
                        "selected_revision": 1, "credential_generation": 1,
                        "scope_sha256": "c" * 64, "price_ack": True, "data_ack": True,
                        "risk_tier": 3, "irreversible": True,
                    })
    decision = authorize(action, policy=AutonomyPolicy(mode="auto"),
                         approval_check=lambda _: True)
    return decision.verdict is Verdict.QUEUE and decision.tier == 3


SELECTION_ACTION_CASES: list[RealityCase] = [RealityCase(
    "action:provider.selection", action_case_name("provider.selection"),
    "a fabricated selection Action without the live owner-service receipt remains queued",
    _probe_provider_selection_unbound_queues,
    metadata={"promotable": False},
)]


async def _probe_custom_endpoint_owner_receipt_unavailable() -> bool:
    """The real owner service rejects both a caller label and a copied receipt Action."""
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch

    from agents.core import settings_db
    from agents.core.autonomy.consent_types import OwnerConsentActor
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.kernel import Action, Verdict, authorize
    from agents.core.llm import custom_endpoint_consent as consent
    from agents.core.llm import custom_endpoints as catalog
    from agents.core.llm.custom_endpoint_service import CustomEndpointService
    from agents.core.llm.providers.packages import ProviderPackageError

    calls: list[Action] = []
    events: list[object] = []
    with tempfile.TemporaryDirectory(prefix="reality-custom-endpoint-") as directory:
        root = Path(directory)

        def kernel(action, *, approval_check):
            calls.append(action)
            copied = Action(kind=action.kind, agent=action.agent, title=action.title,
                            origin=action.origin, scope=action.scope,
                            payload=dict(action.payload))
            if approval_check(copied) or consent.receipt_matches(copied):
                raise AssertionError("copied custom endpoint Action acquired owner receipt")
            decision = authorize(copied, policy=AutonomyPolicy(mode="auto"),
                                 approval_check=approval_check)
            if decision.verdict is not Verdict.QUEUE or decision.tier != 3:
                raise AssertionError("copied custom endpoint Action did not queue")
            return decision

        service = CustomEndpointService(
            root=root / "custom", home="reality-owner", kernel=lambda: kernel,
            audit=SimpleNamespace(log=events.append),
        )
        with (patch.dict(os.environ, {"JARVIS_ACTION_KERNEL": "1"}),
              patch.object(settings_db, "DB_PATH", root / "settings.db"),
              patch.object(settings_db, "_initialized", False)):
            settings_db.init_db(force=True)
            try:
                service.create("synthetic", "Synthetic", "http://127.0.0.1:1234/v1",
                               "synthetic-model", "none", "local", actor="owner")
            except ProviderPackageError:
                pass
            else:
                return False
            if calls or events or catalog.list_endpoints():
                return False
            actor = OwnerConsentActor("owner", "admin", lambda: True,
                                      principal_key="reality-owner")
            try:
                service.create("synthetic", "Synthetic", "http://127.0.0.1:1234/v1",
                               "synthetic-model", "none", "local", actor=actor)
            except ProviderPackageError:
                pass
            else:
                return False
            return (len(calls) == 1 and not events and not catalog.list_endpoints()
                    and catalog.read_choice().active_key is None)


CUSTOM_ENDPOINT_ACTION_CASES: list[RealityCase] = [RealityCase(
    "action:provider.custom_endpoint",
    "action-provider-custom_endpoint-owner-receipt-unavailable",
    "the actual owner service refuses a caller-shaped owner without receipt, catalog or selection",
    _probe_custom_endpoint_owner_receipt_unavailable,
    metadata={"promotable": False},
)]

MEDIA_CAPABILITY_CASES: list[RealityCase] = [
    RealityCase(
        "action:media.present",
        "media-present-verified-rail",
        "a present() through the real director is driver-verified and restorable",
        _probe_media_present_verified_rail,
    ),
    RealityCase(
        "action:media.present",
        "media-present-offline-honest",
        "a driverless device refuses a present() honestly (no fake playback)",
        _probe_media_present_offline_honest,
    ),
    *H29_MEDIA_REALITY_CASES,
]

TOOL_CAPABILITY_CASES: list[RealityCase] = [
    RealityCase(
        "tool:echo",
        tool_case_name("echo"),
        "the live ToolRPC echo handler returns a bounded protocol response",
        _probe_tool_echo_protocol,
    ),
    RealityCase(
        "tool:time",
        tool_case_name("time"),
        "the live ToolRPC time handler returns a numeric timestamp",
        _probe_tool_time_protocol,
    ),
]


def _make_plugin_policy_probe(plugin_id: str, manifest):
    async def _probe() -> bool:
        from agents.core.http_client import PluginEgressError, PluginHTTPClient
        from agents.core.plugin_gate import NetworkAccess, dynamic_domains

        client = PluginHTTPClient(plugin_id)
        client._running_gate = lambda: None     # the shipped manifest, whatever is switched off or waits
        marker = object()
        previous = os.environ.get("JARVIS_STRICT_EGRESS", marker)
        os.environ["JARVIS_STRICT_EGRESS"] = "1"
        # G1 — an administrator's pin answers env_config first; the probe judges the gate
        # under strict egress, so the pin is lifted for the probe and put back after
        from agents.core import env_config

        pins = env_config.pinned_environment()
        if "JARVIS_STRICT_EGRESS" in pins:
            env_config.pin_environment({**pins, "JARVIS_STRICT_EGRESS": "1"})

        def _allowed(url: str) -> bool:
            try:
                client._enforce_egress(url)
                return True
            except PluginEgressError:
                return False

        def _blocked(url: str) -> bool:
            return not _allowed(url)

        try:
            external = "https://93.184.216.34/reality"
            if manifest.network_access is NetworkAccess.NONE:
                return _blocked(external)
            if manifest.network_access is NetworkAccess.LAN:
                return _allowed("http://127.0.0.1:9/reality") and _blocked(external)
            if manifest.network_access is NetworkAccess.RESTRICTED:
                domains = list(manifest.allowed_domains) + dynamic_domains(plugin_id)
                declared_allowed = not domains or _allowed(f"https://{domains[0]}/reality")
                return declared_allowed and _blocked(external)
            if manifest.network_access is NetworkAccess.FULL:
                return _allowed(external)
            return False
        finally:
            if "JARVIS_STRICT_EGRESS" in pins:
                env_config.pin_environment(pins)
            if previous is marker:
                os.environ.pop("JARVIS_STRICT_EGRESS", None)
            else:
                os.environ["JARVIS_STRICT_EGRESS"] = previous
            await client.close()

    return _probe


def _make_component_probe(orch, name: str):
    async def _probe() -> bool:
        registry = getattr(orch, "components", None)
        status = getattr(registry, "status", {}) if registry is not None else {}
        return status.get(name) == "ok" and getattr(orch, name, None) is not None

    return _probe


def _make_skill_probe(orch, name: str):
    async def _probe() -> bool:
        loader = getattr(orch, "skills", None)
        skills = getattr(loader, "skills", {}) if loader is not None else {}
        skill = skills.get(name)
        return skill is not None and getattr(skill, "module", None) is not None

    return _probe


def skill_without_a_program(orch, name: str) -> bool:
    """Whether the loaded skill is only a page for the model: its folder holds no ``main.py``.
    Its case has nothing to run. A skill whose program did not load is not one of these."""
    skill = (getattr(getattr(orch, "skills", None), "skills", None) or {}).get(name)
    folder = getattr(skill, "path", None)
    return (folder is not None and getattr(skill, "module", None) is None
            and not (Path(folder) / "main.py").exists())


def skill_reality_case(orch, name: str) -> RealityCase:
    """The canonical case for one loaded skill — the row the registry lane runs for it,
    and the one ``POST /api/capabilities/skills/{name}/verify`` runs alone (H354)."""
    return RealityCase(
        f"skill:{name}",
        skill_case_name(name),
        f"skill {name} is discovered and its runtime module is loaded",
        _make_skill_probe(orch, name),
    )


def registry_reality_cases(orch) -> list[RealityCase]:
    """Build canonical cases for every plugin and live component/skill registry row."""
    from agents.core.plugin_gate import BUILTIN_PLUGINS

    cases = [
        RealityCase(
            f"plugin:{plugin_id}",
            plugin_case_name(plugin_id),
            f"the {plugin_id} manifest's real egress boundary enforces its declared policy",
            _make_plugin_policy_probe(plugin_id, manifest),
        )
        for plugin_id, manifest in sorted(BUILTIN_PLUGINS.items())
    ]

    registry = getattr(orch, "components", None)
    statuses = getattr(registry, "status", {}) if registry is not None else {}
    cases.extend(
        RealityCase(
            f"component:{name}",
            component_case_name(name),
            f"component {name} has a successful boot status and a constructed runtime object",
            _make_component_probe(orch, name),
        )
        for name in sorted(statuses)
    )

    loader = getattr(orch, "skills", None)
    skills = getattr(loader, "skills", {}) if loader is not None else {}
    cases.extend(skill_reality_case(orch, name) for name in sorted(skills))

    refs = [case.ref for case in cases]
    capability_ids = [case.capability_id for case in cases]
    if len(refs) != len(set(refs)) or len(capability_ids) != len(set(capability_ids)):
        raise ValueError("registry reality cases must have unique refs and capability ids")
    return cases


def all_reality_cases(orch) -> list[RealityCase]:
    """Static rail cases plus cases derived from a booted orchestrator."""
    return [*CASES, *registry_reality_cases(orch)]


CASES: list[RealityCase] = [
    RealityCase(
        "plugin:system-control",
        "egress-none-blocks-external",
        "a no-network plugin's external call is refused by the egress gate",
        _probe_none_blocks_external,
    ),
    RealityCase(
        "plugin:apple-health",
        "egress-lan-allows-local",
        "a LAN plugin's localhost call is allowed by the egress gate",
        _probe_lan_allows_local,
    ),
    RealityCase(
        "plugin:balance",
        "market-money-action-queued",
        "a market-triggered money action is QUEUED by the kernel; read-only monitoring is GRANTed",
        _probe_market_money_action_queued,
    ),
    RealityCase(
        "plugin:social_x",
        "creative-release-queued",
        "a creative release (publish-to-world) is QUEUED by the kernel; drafting is GRANTed",
        _probe_creative_release_queued,
    ),
    # The queue and the worker have no registry entry of their own; the topic digest is the
    # nearest one, so the proactive pack's proof is attached to it.
    RealityCase(
        "plugin:digest",
        "proactive-proposal-night-shift",
        "an owner-approved proposal runs once overnight and is counted in the night share and the "
        "proposal funnel; one above the night limit waits for day",
        _probe_proactive_proposal_night_shift,
        metadata={"pack": "proactive"},
    ),
    RealityCase(
        "component:kill_switch",
        "kernel-kill-switch-denies",
        "an engaged kill-switch makes kernel.authorize DENY; disengaging reaches policy",
        _probe_kill_switch_gates_kernel,
    ),
    RealityCase(
        "component:capabilities",
        "kernel-capability-token-gate",
        "a valid capability token clears the kernel gate; a missing one is DENY",
        _probe_capability_token_gates_kernel,
    ),
    *ACTION_CAPABILITY_CASES,
    *CREDENTIAL_ACTION_CASES,
    *SELECTION_ACTION_CASES,
    *CUSTOM_ENDPOINT_ACTION_CASES,
    *MEDIA_CAPABILITY_CASES,
    *H33_AMBIENT_REALITY_CASES,
    *TOOL_CAPABILITY_CASES,
    *OPERATOR_CAPABILITY_CASES,
    *local_live_cases(),
]
