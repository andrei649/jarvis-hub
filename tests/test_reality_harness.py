"""V1 — reality harness: a green probe (and only a green probe) promotes to VERIFIED.

Offline + deterministic: the framework mechanics use fake probes; the seeded CASES
exercise the *real* egress-policy rail hermetically (no socket). Live cases are skipped
unless JARVIS_REALITY_HARNESS=1; on the scheduled reality lane they run, and the
owner-gated probes degrade honestly (never pass) without the owner's own opt-in.
"""

import asyncio
import contextlib
import json
from types import SimpleNamespace

import pytest

from agents.core import owner_clock
from agents.core.observability import capability_registry as cr
from agents.core.observability import reality_harness as rh
from agents.core.observability.media_reality import H29_MEDIA_REALITY_CASES
from agents.core.observability.reality_harness import RealityCase, run_reality
from tests.fake_local_model import closed_local_url, fake_local_model


def teardown_function():
    cr.clear_verifications()
    cr._OVERRIDES.clear()


@pytest.mark.asyncio
async def test_boot_registry_reality_cases_hold_for_every_wired_capability(tmp_path, monkeypatch):
    """Scheduled reality lane exercises dynamic registry cases, not only static CASES."""
    from agents.core.config import JarvisConfig
    from agents.core.orchestrator import Orchestrator

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_KEY_DIR", str(tmp_path / "keys"))
    orch = Orchestrator(JarvisConfig())
    orch.skills.discover()
    records = {
        record.id: record
        for record in cr.build_records(orch)
        if record.kind in {"plugin", "component", "skill"}
    }
    cases = rh.registry_reality_cases(orch)

    out = await rh.run_reality(cases, promote=False)
    results = {item["capability_id"]: item["passed"] for item in out["results"]}

    # Six default-off image-provider manifests now have separate policy cases.
    default_skills = {"skill:Brief", "skill:PM", "skill:Security Monitor",
                      "skill:System Monitor", "skill:Weather Intel"}
    optional_sources = {"skill:Calendar", "skill:Content", "skill:Email Triage",
                        "skill:Family Store", "skill:Health", "skill:Spotify",
                        "skill:Web Research"}
    assert {capability_id for capability_id, record in records.items()
            if record.kind == "skill"} == default_skills
    assert default_skills.isdisjoint(optional_sources)
    assert len(default_skills | optional_sources) == 12
    # Plugins: the A2A outbound plugin (plugin:a2a, Adopt lane slice 4), the three
    # default-off cloud video providers (G19) and the SMS channel (G16) joined the registry.
    # - camera-frigate, - signal-layer, and the nine messaging manifests (ntfy, whatsapp-bridge,
    # sms-alerts, channel_sms and the five webhook channels), all removed 2026-11-25.
    # + room-peers (H658), - osint_enrich (F25), + provider-key-check (H008), + e2e-sync (H345), + reply-pace (H414),
    # + outbound-webhooks (H409), + own-media-backend (H517), + nous-gateway (H041),
    # + packaged-channels (H091, off until the owner turns it on)
    assert sum(record.kind == "plugin" for record in records.values()) == 49
    # H086 browser broker and H214/H238/H590 pets add construction-status probes.
    assert sum(record.kind == "component" for record in records.values()) == 26
    assert len(cases) == len(records) == 87 - len(optional_sources) == 80
    assert results["component:browser_broker"] is True
    assert results["component:pets"] is True
    assert results["plugin:a2a"] is True
    assert results["plugin:provider-key-check"] is True
    # The six disabled cloud-image plugins still have real manifest egress rails;
    # proving that policy does not change their default-off readiness state.
    default_off = {f"plugin:cloud-image-{provider}" for provider in (
        "fal", "codex", "openrouter", "krea", "xai", "deepinfra")}
    default_off |= {f"plugin:cloud-video-{provider}" for provider in ("fal", "xai", "deepinfra")}
    assert {capability_id for capability_id, record in records.items()
            if record.state == cr.SEAM} == default_off | {"skill:Weather Intel"}
    assert all(results[capability_id] is True for capability_id in default_off)
    assert {capability_id for capability_id, passed in results.items() if not passed} == {
        "skill:Weather Intel"}


async def _ok():
    return True


async def _bad():
    return False


async def _boom():
    raise RuntimeError("rail down")


# ── framework mechanics ────────────────────────────────────────────────────────
async def test_pass_promotes_fail_does_not(monkeypatch):
    monkeypatch.setattr(
        cr,
        "_plugin_records",
        lambda orch=None: [
            cr.CapabilityRecord(id="plugin:p_ok", kind="plugin", state=cr.WIRED),
            cr.CapabilityRecord(id="plugin:p_bad", kind="plugin", state=cr.WIRED),
        ],
    )
    out = await run_reality(
        [
            RealityCase("plugin:p_ok", "ok", "holds", _ok),
            RealityCase("plugin:p_bad", "bad", "fails", _bad),
        ],
        now="2026-06-25T00:00:00+00:00",
    )
    assert out["passed"] == 1 and out["total"] == 2
    assert out["promoted"] == ["plugin:p_ok"]

    states = {r.id: r.state for r in cr.build_records()}
    assert states["plugin:p_ok"] == cr.VERIFIED
    assert states["plugin:p_bad"] == cr.WIRED  # unproven stays wired, never fabricated


async def test_throwing_probe_is_a_failed_contract_not_a_crash():
    out = await run_reality([RealityCase("plugin:x", "boom", "c", _boom)], promote=False)
    assert out["passed"] == 0 and out["total"] == 1
    assert "probe error" in out["results"][0]["detail"]


async def test_wedged_lock_or_probe_times_out_cleanly():
    async def _hang():
        await asyncio.Event().wait()

    out_probe = await run_reality(
        [RealityCase("plugin:x", "hang", "c", _hang)],
        promote=False,
        probe_timeout=0.05,
    )
    assert out_probe["passed"] == 0 and out_probe["total"] == 1
    assert "probe error" in out_probe["results"][0]["detail"]

    assert rh._ONE_CASE.acquire(blocking=False)
    try:
        out_lock = await run_reality(
            [RealityCase("plugin:x", "locked", "c", _ok)],
            promote=False,
            lock_timeout=0.05,
        )
    finally:
        rh._ONE_CASE.release()
    assert out_lock["passed"] == 0 and out_lock["total"] == 1
    assert "lock timed out" in out_lock["results"][0]["detail"]


async def test_live_case_skipped_unless_enabled(monkeypatch):
    monkeypatch.delenv("JARVIS_REALITY_HARNESS", raising=False)
    out = await run_reality([RealityCase("plugin:x", "live", "c", _ok, live=True)])
    assert out["skipped"] == 1 and out["total"] == 0

    monkeypatch.setenv("JARVIS_REALITY_HARNESS", "1")
    out = await run_reality([RealityCase("plugin:x", "live", "c", _ok, live=True)], promote=False)
    assert out["skipped"] == 0 and out["passed"] == 1


async def test_verified_cannot_be_set_for_a_seam_rail(monkeypatch):
    # a green verdict on a capability that is only SEAM (rail not wired) must NOT promote
    monkeypatch.setattr(
        cr,
        "_plugin_records",
        lambda orch=None: [
            cr.CapabilityRecord(id="plugin:seamy", kind="plugin", state=cr.SEAM),
        ],
    )
    await run_reality([RealityCase("plugin:seamy", "ok", "c", _ok)])
    assert cr.build_records()[0].state == cr.SEAM


async def test_manual_demote_overrides_a_verification(monkeypatch):
    monkeypatch.setattr(
        cr,
        "_plugin_records",
        lambda orch=None: [
            cr.CapabilityRecord(id="plugin:p", kind="plugin", state=cr.WIRED),
        ],
    )
    await run_reality([RealityCase("plugin:p", "ok", "c", _ok)])
    assert cr.build_records()[0].state == cr.VERIFIED
    cr.set_override("plugin:p", cr.SEAM)  # human pulls it back down
    assert cr.build_records()[0].state == cr.SEAM


# ── the real seeded cases: prove the egress + kernel kill-switch rails hermetically ──
async def test_seeded_cases_prove_rails_and_promote():
    out = await run_reality(rh.CASES, now="2026-06-25T00:00:00+00:00")
    live_cases = [case for case in rh.CASES if case.live]
    hermetic_count = len(rh.CASES) - len(live_cases)
    if rh.reality_enabled():
        # Scheduled reality lane (JARVIS_REALITY_HARNESS=1): live cases run instead of
        # skipping. On a runner without the owner's double opt-in the owner-gated probes
        # degrade honestly (never a fabricated pass) — tolerate exactly that documented
        # degradation; a hermetic failure or any other live failure is a regression.
        assert out["total"] == len(rh.CASES) and out["skipped"] == 0
        paired = list(zip(rh.CASES, out["results"], strict=True))
        assert [item["name"] for case, item in paired if not case.live and not item["passed"]] == [], rh.format_reality_failures(out)
        for case, item in paired:
            if case.live and not item["passed"]:
                assert item["metadata"].get("status") == "degraded"
                assert str(item["metadata"].get("reason")).startswith("owner_live_")
    else:
        # Unit/PR lane (env unset): live cases are skipped, every hermetic case passes.
        assert out["total"] == out["passed"] == hermetic_count, rh.format_reality_failures(out)
        assert out["skipped"] == len(live_cases)
    assert {"component:kill_switch", "component:capabilities"} <= set(out["promoted"])
    snap = cr.snapshot()  # plugins derive statically (no orch needed)
    states = {c["id"]: c["state"] for c in snap["capabilities"]}
    assert states["plugin:system-control"] == cr.VERIFIED
    assert "plugin:worldview" not in states
    assert states["plugin:apple-health"] == cr.VERIFIED
    assert snap["harness_pending"] is False  # something is now genuinely verified


def test_canonical_seeded_harness_registers_the_h29_media_pack_once():
    h29_names = [case.name for case in H29_MEDIA_REALITY_CASES]
    seeded_names = [case.name for case in rh.CASES]

    assert h29_names
    assert all(seeded_names.count(name) == 1 for name in h29_names)


async def test_kill_switch_rail_is_a_real_hermetic_proof():
    # The kernel kill-switch case proves the deny rail with real primitives (no mock),
    # promotes component:kill_switch, and — crucially — leaves the LIVE kill-switch untouched.
    from agents.core.security.capability import KillSwitch

    out = await run_reality(
        [c for c in rh.CASES if c.capability_id == "component:kill_switch"],
        now="2026-06-25T00:00:00+00:00",
    )
    assert out["total"] == 1 and out["passed"] == 1
    assert out["promoted"] == ["component:kill_switch"]
    assert "component:kill_switch" in cr._VERIFICATIONS
    assert KillSwitch().is_halted("global") is False  # the probe's temp store stayed isolated


async def test_capability_token_rail_is_a_real_hermetic_proof():
    # The capability-token case proves the other half of the kernel gate-1 with a real
    # CapabilityBroker (valid token clears, missing token DENYs) and promotes the record.
    out = await run_reality(
        [c for c in rh.CASES if c.capability_id == "component:capabilities"],
        now="2026-06-25T00:00:00+00:00",
    )
    assert out["total"] == 1 and out["passed"] == 1
    assert out["promoted"] == ["component:capabilities"]
    assert "component:capabilities" in cr._VERIFICATIONS


# ── the proactive pack (P1): propose → approve → run once overnight → counted ──
def _proactive_cases():
    return [c for c in rh.CASES if c.name == "proactive-proposal-night-shift"]


async def test_the_proactive_pack_case_passes_and_verifies_an_existing_registry_entry():
    before = {record.id: record.state for record in cr.build_records()}
    assert before["plugin:digest"] == cr.WIRED      # the entry exists; the case adds none

    out = await run_reality(_proactive_cases(), now="2026-12-24T00:00:00+00:00")

    assert out["total"] == out["passed"] == 1, rh.format_reality_failures(out)
    assert out["promoted"] == ["plugin:digest"]
    after = {record.id: record.state for record in cr.build_records()}
    assert after == {**before, "plugin:digest": cr.VERIFIED}
    # What the person who ran the harness reads: the two reported numbers themselves.
    shown = out["results"][0]["metadata"]
    assert shown["pack"] == "proactive"
    assert shown["night_shift"]["done"] == 1 and shown["night_shift"]["pct"] == 1.0
    assert {key: shown["proposal_funnel"][key] for key in
            ("proposed", "surfaced", "accepted", "rejected", "pending")} == {
        "proposed": 2, "surfaced": 2, "accepted": 1, "rejected": 0, "pending": 1}


async def test_the_proactive_pack_case_leaves_the_hubs_store_stop_and_ungoverned_count_alone(
    tmp_path, monkeypatch
):
    from agents.core.kernel.metrics import KERNEL_METRICS
    from agents.core.security.capability import KillSwitch

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    hub_stop = str(tmp_path / "hub-kill.json")
    monkeypatch.setattr(KillSwitch.__init__, "__defaults__", (hub_stop,))
    KillSwitch().engage("global", reason="the owner's halt")
    ungoverned = KERNEL_METRICS.snapshot()["ungoverned_actions"]

    out = await run_reality(_proactive_cases(), promote=False)

    assert out["passed"] == 1, rh.format_reality_failures(out)
    assert not list((tmp_path / "home").rglob("*.db"))
    assert KERNEL_METRICS.snapshot()["ungoverned_actions"] == ungoverned
    assert KillSwitch(path=hub_stop).is_halted("global")


def _no_night_limit(monkeypatch):
    from agents.core.autonomy import worker

    monkeypatch.setattr(worker, "night_tier_cap", lambda *_args: None)


def _nothing_asks(monkeypatch):
    from agents.core.autonomy.policy import AutonomyPolicy, Decision, RiskTier

    monkeypatch.setattr(AutonomyPolicy, "decide",
                        lambda self, action, **_kw: Decision("act", RiskTier.REVERSIBLE, "broken"))


def _work_runs_twice(monkeypatch):
    from agents.core.autonomy.worker import AutonomyWorker

    execute = AutonomyWorker._execute

    async def twice(self, task):
        await execute(self, task)
        return await execute(self, task)

    monkeypatch.setattr(AutonomyWorker, "_execute", twice)


def _night_is_not_counted(monkeypatch):
    from agents.core.observability import north_star

    monkeypatch.setattr(north_star, "_local_hour", lambda *_a: None)


def _cards_do_not_reach_the_owner(monkeypatch):
    from agents.core.autonomy.worker import AutonomyWorker

    async def lost(self, *_args, **_kwargs):
        return False

    monkeypatch.setattr(AutonomyWorker, "_maybe_push", lost)


@pytest.mark.parametrize("breakage", [
    _no_night_limit, _nothing_asks, _work_runs_twice, _night_is_not_counted,
    _cards_do_not_reach_the_owner])
async def test_the_proactive_pack_case_fails_when_a_rail_it_names_is_broken(breakage, monkeypatch):
    breakage(monkeypatch)
    out = await run_reality(_proactive_cases())
    assert out["total"] == 1 and out["passed"] == 0
    assert out["results"][0]["detail"] == "contract NOT held"      # judged, not crashed
    assert out["promoted"] == []


async def test_the_hub_loop_holds_an_approved_task_above_the_night_limit_until_day(
    tmp_path, monkeypatch
):
    """The case asks ``night_tier_cap`` for the limit; the hub's own loop runs on the same answer."""
    from agents.core import autonomy_coordinator, estop
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.autonomy.worker import AutonomyWorker
    from agents.core.security.capability import KillSwitch

    ran = []

    async def execute(task):
        ran.append(task.kind)
        return {"ok": True}

    queue = TaskQueue(str(tmp_path / "queue.db")).initialize()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(mode="ask"), executor=execute,
                            kill_switch=KillSwitch(path=str(tmp_path / "kill.json")))
    hour = owner_clock.at().hour
    settings = {
        "autonomy.mode": "ask", "autonomy.night_shift": True,
        "autonomy.night_start": hour, "autonomy.night_end": (hour + 2) % 24,
        "system.error_backlog_sync_enabled": False,
    }
    orch = SimpleNamespace(
        autonomy=worker, autonomy_queue=queue, observer=None, event_watcher=None, reflector=None,
        ingestion_watcher=None, get_setting=lambda key, default=None: settings.get(key, default))
    coordinator = autonomy_coordinator.AutonomyCoordinator(orch)

    async def no_drain():
        return None

    monkeypatch.setattr(coordinator, "_drain_workflow_pending", no_drain)
    monkeypatch.setattr(estop, "check_paused", lambda *_args: False)

    async def one_cycle():
        sleeps = 0

        async def sleep(_seconds):
            nonlocal sleeps
            sleeps += 1
            if sleeps == 2:
                raise asyncio.CancelledError

        with monkeypatch.context() as patch:
            patch.setattr(asyncio, "sleep", sleep)
            with contextlib.suppress(asyncio.CancelledError):
                await coordinator.loop()

    try:
        for kind in ("draft_summary", "restart_service"):
            task = await worker.submit("jarvis", kind, kind)
            assert task.status == "blocked"
            await worker.apply_decision(task.id, "accept", decided_by="owner")
        await one_cycle()
        assert ran == ["draft_summary"]
        settings["autonomy.night_shift"] = False
        await one_cycle()
        assert ran == ["draft_summary", "restart_service"]
    finally:
        queue.close()


# ── the local live contracts: the owner's own model server and installed Chrome ──────

def _live(name):
    (case,) = [case for case in rh.CASES if case.name == name]
    return case


async def _run_model_case(monkeypatch, lm_studio, ollama=None):
    monkeypatch.setenv("JARVIS_REALITY_HARNESS", "1")
    monkeypatch.setenv("JARVIS_LM_STUDIO_URL", lm_studio)
    monkeypatch.setenv("JARVIS_OLLAMA_URL", ollama or closed_local_url())
    out = await run_reality([_live("local-model-live")])
    return out, out["results"][0]


async def test_the_local_live_cases_are_skipped_and_touch_nothing_with_the_harness_off(monkeypatch):
    monkeypatch.delenv("JARVIS_REALITY_HARNESS", raising=False)
    cases = [_live("local-model-live"), _live("installed-chrome-live")]
    assert all(case.live and case.metadata["promotable"] is False for case in cases)
    with fake_local_model() as server:
        monkeypatch.setenv("JARVIS_LM_STUDIO_URL", server.url)
        out = await run_reality(cases)
    assert out["skipped"] == 2 and out["total"] == 0 and server.requests == []


async def test_a_model_on_this_machine_passes_with_a_receipt_that_says_local(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", closed_local_url())      # a proxy of the shell is not used
    with fake_local_model() as server:
        out, item = await _run_model_case(monkeypatch, server.url)
    assert item["passed"] is True, item
    receipt = item["metadata"]
    assert receipt["locality"] == "local"
    assert (receipt["provider"], receipt["model"], receipt["server"]) == (
        "lm-studio", "synthetic-model", server.url)
    assert receipt["cost_basis"] == "local_zero" and receipt["api_calls"] == 1
    assert receipt["hub_data_opened"] is False
    # The question went through an agent's own turn, so it carries the agent's persona.
    (asked,) = [body for path, body in server.requests if path == "/v1/chat/completions"]
    assert "Ultron" in json.dumps(asked)
    assert out["promoted"] == []  # a live run on one machine promotes nothing


async def test_a_model_on_ollama_is_asked_for_by_its_local_only_name(monkeypatch):
    with fake_local_model(model="synthetic:latest", ollama=True) as server:
        _out, item = await _run_model_case(monkeypatch, closed_local_url(), server.url)
    assert item["passed"] is True, item
    receipt = item["metadata"]
    assert (receipt["locality"], receipt["provider"], receipt["cost_basis"]) == (
        "local", "ollama", "local_zero")
    asked = [body["model"] for path, body in server.requests if path in {"/api/generate", "/api/chat"}]
    assert asked == ["synthetic:latest:local"]


async def test_a_case_that_reaches_for_the_hubs_data_is_refused_and_fails(monkeypatch):
    from agents.core.observability import local_live_reality
    from agents.core.paths import app_root

    # The shipped persona stands in for the hub's data: the case does read that file.
    monkeypatch.setattr(local_live_reality, "hub_data_roots", lambda: [app_root() / "agents" / "ultron"])
    with fake_local_model() as server:
        _out, item = await _run_model_case(monkeypatch, server.url)
    assert item["passed"] is False and item["metadata"]["hub_data_opened"] is True
    assert "refused" in item["detail"]


def test_a_hub_still_cannot_be_given_a_loopback_browser_page(monkeypatch):
    from agents.core.browser_runtime import BrowserRuntime

    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    with pytest.raises(ValueError, match="test-only"):
        BrowserRuntime(queue=None, approved_task=lambda: None, authorizer=None, enqueue=None,
                       execution_check=None, fixture_origin="http://fixture.browser.test:4321")


async def test_with_no_model_server_the_case_was_not_exercised_and_does_not_pass(monkeypatch):
    out, item = await _run_model_case(monkeypatch, closed_local_url())
    assert item["passed"] is False and out["passed"] == 0
    assert item["detail"].startswith("not exercised on this host: ")
    assert item["metadata"]["reason"] == "owner_live_model_server_missing"
    assert "locality" not in item["metadata"]


async def test_a_model_address_off_this_machine_is_refused_before_anything_is_sent(monkeypatch):
    from agents.core.observability import local_live_reality

    def never(*_args, **_kwargs):
        raise AssertionError("a child was started for an address off this machine")

    monkeypatch.setattr(local_live_reality.subprocess, "run", never)
    for lm_studio, ollama in (("http://192.0.2.7:1234", None),
                              (closed_local_url(), "https://models.example.com"),
                              ("http://127.0.0.1.example.com:1234", None),
                              ("127.0.0.1:1234", None)):      # this computer, but not an address to call
        _out, item = await _run_model_case(monkeypatch, lm_studio, ollama)
        assert item["passed"] is False
        assert item["metadata"]["reason"] == "owner_live_model_address_not_loopback"
        assert "is not an http address of this computer" in item["detail"]
    # Under the preferred spelling too: another machine is refused, not replaced by the usual port.
    monkeypatch.delenv("JARVIS_LM_STUDIO_URL")
    monkeypatch.setenv("NERVA_LM_STUDIO_URL", "http://192.0.2.7:1234")
    out = await run_reality([_live("local-model-live")])
    assert out["results"][0]["detail"].startswith(
        "not exercised on this host: NERVA_LM_STUDIO_URL is not an http address of this computer")


def test_a_blank_model_address_means_the_usual_port_as_in_the_hub(monkeypatch):
    from agents.core.observability.local_live_reality import _model_environment

    for name in ("JARVIS_LM_STUDIO_URL", "JARVIS_OLLAMA_URL"):
        monkeypatch.setenv(name, " ")
    assert _model_environment({}) == {"JARVIS_LM_STUDIO_URL": "http://localhost:1234",
                                      "JARVIS_OLLAMA_URL": "http://localhost:11434"}


async def test_a_local_model_that_fails_to_answer_is_a_failure_and_is_not_excused(monkeypatch):
    with fake_local_model(status=500) as server:
        _out, item = await _run_model_case(monkeypatch, server.url)
    assert item["passed"] is False
    assert not str(item["metadata"].get("reason", "")).startswith("owner_live_")
    assert not item["detail"].startswith("not exercised")


async def test_the_installed_chrome_case_runs_an_approved_plan_or_says_what_is_missing(monkeypatch):
    """With Playwright and Chrome present this drives the real browser; without them the
    case names what is missing and does not pass."""
    import importlib.util

    from agents.core.browser_runtime import _chrome_binary

    monkeypatch.setenv("JARVIS_REALITY_HARNESS", "1")
    out = await run_reality([_live("installed-chrome-live")])
    item = out["results"][0]
    if importlib.util.find_spec("playwright") is None:
        assert item["passed"] is False
        assert item["metadata"]["reason"] == "owner_live_browser_library_missing"
        assert "requirements-browser.txt" in item["detail"]
    elif not _chrome_binary():
        assert item["passed"] is False
        assert item["metadata"]["reason"] == "owner_live_browser_missing"
    else:
        assert item["passed"] is True, item
        receipt = item["metadata"]
        assert receipt["locality"] == "local" and receipt["hub_data_opened"] is False
        assert receipt["clicks"] == 1 and receipt["started_before_approval"] is False
        assert receipt["profile_removed"] is True
