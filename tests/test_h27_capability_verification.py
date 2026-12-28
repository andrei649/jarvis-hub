from functools import lru_cache
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from agents.core.capability_manifests import ACTION_CAPABILITY_MANIFESTS
from agents.core.observability import capability_registry as cr
from agents.core.observability import reality_harness as rh
from agents.core.observability.reality_harness import (
    ACTION_CAPABILITY_CASES,
    CASES,
    CREDENTIAL_ACTION_CASES,
    CUSTOM_ENDPOINT_ACTION_CASES,
    SELECTION_ACTION_CASES,
    TOOL_CAPABILITY_CASES,
    RealityCase,
    all_reality_cases,
    registry_reality_cases,
    run_reality,
)
from agents.core.tool_rpc import ToolRPCServer

H696_DEFAULT_SKILL_IDS = {
    "skill:Brief", "skill:PM", "skill:Security Monitor",
    "skill:System Monitor", "skill:Weather Intel",
}
H696_OPTIONAL_SKILL_TITLES = {
    "calendar": "Calendar", "content": "Content", "email_triage": "Email Triage",
    "family_store": "Family Store", "health": "Health", "spotify": "Spotify",
    "web_research": "Web Research",
}


def _assert_h696_boot_skill_split(records):
    """Seven preserved optional sources account for the seven removed boot IDs."""
    root = Path(__file__).resolve().parents[1]
    optional_ids = {f"skill:{title}" for title in H696_OPTIONAL_SKILL_TITLES.values()}
    assert len(optional_ids) == 7
    for slug, title in H696_OPTIONAL_SKILL_TITLES.items():
        source = root / "optional-skills" / slug / "SKILL.md"
        assert source.read_text(encoding="utf-8").splitlines()[0] == f"# {title}"
        assert not (root / "skills" / slug).exists()
    boot_skill_ids = {record.id for record in records if record.kind == "skill"}
    assert boot_skill_ids == H696_DEFAULT_SKILL_IDS
    assert boot_skill_ids.isdisjoint(optional_ids)
    assert len(boot_skill_ids | optional_ids) == 12


def teardown_function():
    cr.clear_verifications()


def _tool_orch():
    server = ToolRPCServer()
    server.register_tool("echo", lambda args: args, description="Echo.", capability_id="tool:echo")
    server.register_tool("time", lambda args: args, description="Time.", capability_id="tool:time")
    return SimpleNamespace(
        tool_rpc=server,
        components=SimpleNamespace(status={}),
        skills=SimpleNamespace(skills={}),
    )


@lru_cache(maxsize=1)
def _registry_orch():
    from agents.core.config import JarvisConfig
    from agents.core.orchestrator import Orchestrator

    orch = Orchestrator(JarvisConfig())
    orch.skills.discover()
    return orch


def test_reality_case_has_stable_reference():
    async def probe():
        return True

    case = RealityCase("tool:x", "tool-x-protocol", "works", probe)
    assert case.ref == "reality-v1:tool-x-protocol"


def test_reality_coverage_gate_explains_every_invalid_proof_binding():
    async def probe():
        return True

    checker = getattr(rh, "reality_coverage_gaps", None)
    assert checker is not None, "the readiness matrix has no executable coverage gate"

    records = [
        cr.CapabilityRecord(
            id="tool:healthy",
            kind="tool",
            state=cr.WIRED,
            verification="reality-v1:healthy",
        ),
        cr.CapabilityRecord(
            id="tool:missing",
            kind="tool",
            state=cr.WIRED,
            verification="reality-v1:missing",
        ),
        cr.CapabilityRecord(
            id="tool:duplicate",
            kind="tool",
            state=cr.WIRED,
            verification="reality-v1:duplicate",
        ),
        cr.CapabilityRecord(
            id="tool:mismatch",
            kind="tool",
            state=cr.WIRED,
            verification="reality-v1:mismatch",
        ),
        cr.CapabilityRecord(
            id="tool:non-promotable",
            kind="tool",
            state=cr.WIRED,
            verification="reality-v1:non-promotable",
        ),
    ]
    cases = [
        RealityCase("tool:healthy", "healthy", "covered", probe),
        RealityCase("tool:duplicate", "duplicate", "first", probe),
        RealityCase("tool:duplicate", "duplicate", "second", probe),
        RealityCase("tool:someone-else", "mismatch", "wrong capability", probe),
        RealityCase(
            "tool:non-promotable",
            "non-promotable",
            "cannot certify readiness",
            probe,
            metadata={"promotable": False},
        ),
    ]

    assert checker(records, cases) == {
        "tool:missing": "missing-case",
        "tool:duplicate": "duplicate-case",
        "tool:mismatch": "capability-mismatch",
        "tool:non-promotable": "non-promotable-case",
    }


def test_every_action_and_live_tool_verification_ref_matches_a_real_case():
    cases = {case.ref: case for case in ACTION_CAPABILITY_CASES + CREDENTIAL_ACTION_CASES + SELECTION_ACTION_CASES
             + CUSTOM_ENDPOINT_ACTION_CASES
             + TOOL_CAPABILITY_CASES}
    assert len(cases) == (len(ACTION_CAPABILITY_CASES) + len(CREDENTIAL_ACTION_CASES)
                          + len(SELECTION_ACTION_CASES) + len(CUSTOM_ENDPOINT_ACTION_CASES)
                          + len(TOOL_CAPABILITY_CASES))
    assert not any(case.capability_id == "action:provider.credential" for case in ACTION_CAPABILITY_CASES)
    assert not any(case.capability_id == "action:provider.selection" for case in ACTION_CAPABILITY_CASES)
    assert not any(case.capability_id == "action:provider.custom_endpoint" for case in ACTION_CAPABILITY_CASES)
    assert CREDENTIAL_ACTION_CASES[0].metadata["promotable"] is False
    assert SELECTION_ACTION_CASES[0].metadata["promotable"] is False
    assert CUSTOM_ENDPOINT_ACTION_CASES[0].metadata["promotable"] is False
    assert ACTION_CAPABILITY_MANIFESTS["provider.custom_endpoint"].verification == (
        "reality-v1:action-provider-custom_endpoint-owner-receipt-unavailable")
    from agents.core.capability_verification import action_verification_ref
    assert action_verification_ref("provider.custom_endpoint") == (
        "reality-v1:action-provider-custom_endpoint-owner-receipt-unavailable")
    assert action_verification_ref("plugin.load") == "reality-v1:action-plugin-load-kernel-halt"

    for manifest in ACTION_CAPABILITY_MANIFESTS.values():
        assert manifest.verification in cases
        assert cases[manifest.verification].capability_id == manifest.id

    voice = ACTION_CAPABILITY_MANIFESTS["settings.voice_command"]
    assert voice.verification == "reality-v1:action-settings-voice_command-kernel-halt"
    assert cases[voice.verification].capability_id == "action:settings.voice_command"
    update = ACTION_CAPABILITY_MANIFESTS["hub.update"]
    assert update.verification == "reality-v1:action-hub-update-signed-late-revocation"
    assert cases[update.verification].capability_id == "action:hub.update"
    assert "signed human" in cases[update.verification].contract

    tools = [record for record in cr.build_records(_tool_orch()) if record.kind == "tool"]
    assert {record.id for record in tools} == {"tool:echo", "tool:time"}
    for record in tools:
        assert record.verification in cases
        assert cases[record.verification].capability_id == record.id


@pytest.mark.asyncio
async def test_all_executable_capability_cases_pass_hermetically_without_flag_leak(monkeypatch):
    monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "before")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "before")

    result = await run_reality(
        ACTION_CAPABILITY_CASES + TOOL_CAPABILITY_CASES,
        promote=False,
        now="2026-07-12T00:00:00+00:00",
    )

    assert {"action:checkpoint.restore", "action:checkpoint.maintenance", "action:kanban.worker",
            "action:research"}.issubset(
        {case.capability_id for case in ACTION_CAPABILITY_CASES}
    )
    assert {case.capability_id for case in ACTION_CAPABILITY_CASES if
            case.capability_id == "action:plugin.load"} == {"action:plugin.load"}
    assert any(case.capability_id == "action:memory.forget" for case in ACTION_CAPABILITY_CASES)
    assert result["total"] == 105
    assert result["passed"] == 105, rh.format_reality_failures(result)
    assert result["skipped"] == 0
    assert result["promoted"] == []
    assert all(item["passed"] for item in result["results"]), rh.format_reality_failures(result)
    assert __import__("os").environ["JARVIS_UNIFIED_ACTION_API"] == "before"
    assert __import__("os").environ["JARVIS_ACTION_KERNEL"] == "before"


@pytest.mark.asyncio
async def test_green_action_case_promotes_only_through_reality_runner():
    case = ACTION_CAPABILITY_CASES[0]
    before = {record.id: record for record in cr.build_records()}[case.capability_id]
    assert before.state == cr.WIRED

    result = await run_reality([case], promote=True, now="2026-07-12T00:00:00+00:00")

    assert result["promoted"] == [case.capability_id]
    after = {record.id: record for record in cr.build_records()}[case.capability_id]
    assert after.state == cr.VERIFIED
    assert after.harness_id == "reality-v1"


@pytest.mark.asyncio
async def test_owner_credential_negative_case_cannot_verify_or_use_generic_facade(monkeypatch):
    from agents.core.capability_actions import CapabilityActionAPI

    case = CREDENTIAL_ACTION_CASES[0]
    before = {record.id: record for record in cr.build_records()}[case.capability_id]
    assert before.state == cr.WIRED
    result = await run_reality([case], promote=True, now="2026-07-12T00:00:00+00:00")
    assert result["passed"] == 1 and result["promoted"] == []
    after = {record.id: record for record in cr.build_records()}[case.capability_id]
    assert after.state == cr.WIRED and after.harness_id is None
    monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "1")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    generic = await CapabilityActionAPI().perform(case.capability_id, {
        "provider_id": "synthetic", "artifact_id": "a" * 32,
        "package_hash": "b" * 64, "operation": "write"})
    assert generic.status == "refused" and generic.reason == "implementation_unbound"


@pytest.mark.asyncio
async def test_owner_selection_negative_case_cannot_verify_or_use_generic_facade(monkeypatch):
    from agents.core.capability_actions import CapabilityActionAPI
    from agents.core.kernel import Action
    from agents.core.llm.providers.install_service import selection_receipt_matches

    case = SELECTION_ACTION_CASES[0]
    before = {record.id: record for record in cr.build_records()}[case.capability_id]
    assert before.state == cr.WIRED
    fabricated = Action(kind="provider.selection", agent="jarvis", scope="provider:synthetic",
                        payload={"schema": "provider-selection-v1", "risk_tier": 3})
    assert selection_receipt_matches(fabricated) is False
    result = await run_reality([case], promote=True, now="2026-07-12T00:00:00+00:00")
    assert result["passed"] == 1 and result["promoted"] == []
    after = {record.id: record for record in cr.build_records()}[case.capability_id]
    assert after.state == cr.WIRED and after.harness_id is None
    monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "1")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    generic = await CapabilityActionAPI().perform(case.capability_id, {
        "provider_id": "synthetic", "artifact_id": "a" * 32,
        "package_hash": "b" * 64, "model": "synthetic-model", "operation": "select"})
    assert generic.status == "refused" and generic.reason == "implementation_unbound"


@pytest.mark.asyncio
async def test_custom_endpoint_owner_receipt_negative_cannot_promote(monkeypatch):
    from agents.core.capability_actions import CapabilityActionAPI

    case = CUSTOM_ENDPOINT_ACTION_CASES[0]
    before = {record.id: record for record in cr.build_records()}[case.capability_id]
    assert before.state == cr.WIRED
    result = await run_reality([case], promote=True, now="2026-07-12T00:00:00+00:00")
    assert result["passed"] == 1 and result["promoted"] == []
    after = {record.id: record for record in cr.build_records()}[case.capability_id]
    assert after.state == cr.WIRED and after.harness_id is None
    monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "1")
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    generic = await CapabilityActionAPI().perform(case.capability_id, {
        "key": "synthetic", "base_url": "http://127.0.0.1:1234/v1",
        "model": "synthetic-model", "operation": "create"})
    assert generic.status == "refused" and generic.reason == "implementation_unbound"


def test_every_boot_registry_verification_ref_matches_one_real_case():
    orch = _registry_orch()
    records = [
        record
        for record in cr.build_records(orch)
        if record.kind in {"plugin", "component", "skill"}
    ]
    cases = registry_reality_cases(orch)
    by_ref = {case.ref: case for case in cases}

    _assert_h696_boot_skill_split(records)
    # Six independent, default-off image-provider manifests each need a policy case, and so
    # does the G14 ``a2a`` egress manifest.
    # 89 before H696: + plugin:a2a (A2A outbound), the three default-off cloud video
    # providers (G19) and plugin:channel_sms (G16); H696 moved the optional skills out of
    # the boot registry; + plugin:room-peers (H658 remote room members' egress).
    # H086 browser_broker and H214/H238/H590 pets add two constructed-component probes.
    # - plugin:signal-layer and the nine messaging manifests (ntfy, whatsapp-bridge, sms-alerts,
    # channel_sms and the five webhook channels), removed 2026-11-25; - plugin:osint_enrich (F25).
    # + plugin:provider-key-check (H008): the egress rail of `nerva doctor --providers`.
    # + plugin:stock-quotes: the quotes of the owner's watchlist (T-0.39).
    # + plugin:reply-pace: how quickly each model answers (H414).
    # + the lifecycle webhooks (H409) and the owner's own media backends (H517).
    # + plugin:nous-gateway (H041) and plugin:packaged-channels (H091).
    assert len(records) == len(cases) == len(by_ref) == 87 - len(H696_OPTIONAL_SKILL_TITLES) == 80
    assert by_ref["reality-v1:plugin:cloud-image"].capability_id == "plugin:cloud-image"
    assert by_ref["reality-v1:plugin:kanban-attachments"].capability_id == "plugin:kanban-attachments"
    assert {
        kind: sum(case.capability_id.startswith(f"{kind}:") for case in cases)
        for kind in ("plugin", "component", "skill")
    } == {
        "plugin": 49,
        "component": 26,
        "skill": 5,
    }
    assert len({case.capability_id for case in cases}) == 80
    assert by_ref["reality-v1:plugin:provider-key-check"].capability_id == "plugin:provider-key-check"
    for name in ("browser_broker", "pets"):
        assert orch.components.status[name] == "ok"
        assert getattr(orch, name) is not None
        assert by_ref[f"reality-v1:component:{name}"].capability_id == f"component:{name}"
    for record in records:
        assert record.verification in by_ref
        assert by_ref[record.verification].capability_id == record.id

    combined = all_reality_cases(orch)
    assert combined[: len(CASES)] == CASES
    assert len(combined) == len(CASES) + 80
    all_refs = [case.ref for case in combined]
    assert len(all_refs) == len(set(all_refs))

    tool_records = [record for record in cr.build_records(_tool_orch()) if record.kind == "tool"]
    verification_pairs = [
        (manifest.verification, manifest.id) for manifest in ACTION_CAPABILITY_MANIFESTS.values()
    ] + [(record.verification, record.id) for record in [*tool_records, *records]]
    assert ("reality-v1:action-plugin-load-kernel-halt", "action:plugin.load") in verification_pairs
    assert ("reality-v1:action-provider-credential-kernel-halt", "action:provider.credential") in verification_pairs
    assert ("reality-v1:action-provider-selection-kernel-halt", "action:provider.selection") in verification_pairs
    assert ("reality-v1:action-provider-custom_endpoint-owner-receipt-unavailable",
            "action:provider.custom_endpoint") in verification_pairs
    assert len(ACTION_CAPABILITY_MANIFESTS) == 106
    assert len(tool_records) == 2
    # + the three default-off cloud video providers, + channel_sms (G16), + hook.exec (G17),
    # + plugin:room-peers (H658), browser_broker, pets, and 47 DRA-59 task kinds; - osint_enrich (F25)
    # + skills.publish_target (H352), admin.provider_key_pool (H033), a2a.task (H246), session.board_wake (H472), hub.update_channel (H173),
    # + system.uninstall (H174), admin.maintenance (H190), ui_plugins.install (H211), git.action (H186),
    # + files.move (H142), files.trash (H184), room.discussion_turn (H656), admin.execution_target (H219) and extensions.source_add (H356)
    assert len(verification_pairs) == 106 + 2 + 80 == 188
    for verification_ref, capability_id in verification_pairs:
        matches = [case for case in combined if case.ref == verification_ref]
        assert len(matches) == 1
        assert matches[0].capability_id == capability_id


@pytest.mark.asyncio
async def test_registry_policy_cases_pass_while_default_off_plugins_remain_seams(monkeypatch):
    monkeypatch.setenv("JARVIS_STRICT_EGRESS", "0")
    orch = _registry_orch()
    records = {record.id: record for record in cr.build_records(orch)}
    cases = registry_reality_cases(orch)

    result = await run_reality(cases, promote=False)
    by_id = {item["capability_id"]: item for item in result["results"]}

    _assert_h696_boot_skill_split(records.values())
    # + browser_broker and pets construction probes; - signal-layer; - nine messaging manifests;
    # - osint_enrich; + provider-key-check, reply-pace, nous-gateway, packaged-channels
    assert result["total"] == 80
    assert result["passed"] == 79, rh.format_reality_failures(result, excusable={"skill:Weather Intel"})
    assert by_id["component:browser_broker"]["passed"] is True
    assert by_id["component:pets"]["passed"] is True
    assert by_id["plugin:provider-key-check"]["passed"] is True
    assert result["skipped"] == 0
    assert all(
        by_id[case.capability_id]["passed"]
        for case in cases
        if records[case.capability_id].state == cr.WIRED
    ), rh.format_reality_failures(result, excusable={"skill:Weather Intel"})
    # An egress policy can be executable even though its optional producer is
    # disabled by default. This proof does not promote the provider to WIRED.
    default_off = {f"plugin:cloud-image-{provider}" for provider in (
        "fal", "codex", "openrouter", "krea", "xai", "deepinfra")}
    default_off |= {f"plugin:cloud-video-{provider}" for provider in ("fal", "xai", "deepinfra")}
    assert {capability_id for capability_id, record in records.items()
            if record.state == cr.SEAM} == default_off | {"skill:Weather Intel"}
    assert all(by_id[capability_id]["passed"] for capability_id in default_off)
    assert by_id["skill:Weather Intel"]["passed"] is False
    assert __import__("os").environ["JARVIS_STRICT_EGRESS"] == "0"


@pytest.mark.asyncio
async def test_intentional_skill_seam_cannot_be_promoted():
    orch = _registry_orch()
    case = next(
        case for case in registry_reality_cases(orch) if case.capability_id == "skill:Weather Intel"
    )

    result = await run_reality([case], promote=True, now="2026-07-12T00:00:00+00:00")

    assert result["passed"] == 0
    assert result["promoted"] == []
    after = {record.id: record for record in cr.build_records(orch)}[case.capability_id]
    assert after.state == cr.SEAM
    assert after.harness_id is None


@pytest.mark.asyncio
async def test_component_and_skill_construction_mismatches_fail_closed():
    fake_orch = SimpleNamespace(
        components=SimpleNamespace(status={"broken": "ok"}),
        broken=None,
        skills=SimpleNamespace(
            skills={
                "Missing Module": SimpleNamespace(module=None),
                "Loaded Module": SimpleNamespace(module=ModuleType("loaded")),
            }
        ),
    )
    cases = {
        case.capability_id: case
        for case in registry_reality_cases(fake_orch)
        if case.capability_id in {"component:broken", "skill:Missing Module", "skill:Loaded Module"}
    }

    result = await run_reality(list(cases.values()), promote=False)
    by_id = {item["capability_id"]: item["passed"] for item in result["results"]}

    assert by_id == {
        "component:broken": False,
        "skill:Missing Module": False,
        "skill:Loaded Module": True,
    }


@pytest.mark.asyncio
async def test_action_case_fails_closed_when_manifest_implementation_is_missing():
    """ADV-087: a green action case must certify the declared actuator exists —
    a manifest whose implementation does not resolve may not pass its rail probe."""
    from dataclasses import replace

    from agents.core.observability.reality_harness import _make_action_kernel_probe

    manifest = ACTION_CAPABILITY_MANIFESTS["node.dispatch"]
    broken = replace(manifest, implementation="agents.core.node_mesh:NodeMesh.no_such_actuator")
    case = RealityCase(
        broken.id,
        "action-broken-implementation",
        "a manifest whose declared implementation does not resolve must not certify",
        _make_action_kernel_probe(broken),
    )

    result = await run_reality([case], promote=False, now="2026-08-11T00:00:00+00:00")

    assert result["passed"] == 0
    assert result["results"][0]["passed"] is False


@pytest.mark.asyncio
async def test_action_case_records_the_implementation_it_certified():
    """The green case's evidence names the resolved actuator, not just the refusal."""
    case = ACTION_CAPABILITY_CASES[0]

    result = await run_reality([case], promote=False, now="2026-08-11T00:00:00+00:00")

    item = result["results"][0]
    assert item["passed"] is True
    assert item["metadata"]["implementation_resolves"] is True
    assert ":" in item["metadata"]["implementation"]
