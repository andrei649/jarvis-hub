"""H570 — the capability registry, the consent screen, and pip entry-point declarations.

What the owner can do: read every capability an extension asks for with its risk
sentence and what changed since they last agreed, before anything is recorded; and
check descriptors that installed Python distributions declare.

What an attacker cannot do: get consent recorded from a pipe without ``--yes``; smuggle
terminal text through the hub's diff; make Nerva import an installed distribution's
code by declaring an extension; ship a descriptor that is not in the distribution's
RECORD, or one behind a symlink.
"""

from __future__ import annotations

import io
import json
from importlib import metadata
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents import web
from agents.cli.nerva import Context, main
from agents.core.extensions.capabilities import (
    CAPABILITY_REGISTRY,
    EVENT_RISKS,
    consent_screen,
    registry_problems,
    render_screen,
)
from agents.core.extensions.consent import (
    CHANGED,
    GRANTED,
    NOT_GRANTED,
    ExtensionConsentStore,
    declared_digest,
    granted_surface,
)
from agents.core.extensions.distribution import descriptor_member, installed_declarations
from agents.core.extensions.doctor import doctor_installed
from agents.core.extensions.manifest import CAPABILITIES, ManifestError, parse_manifest
from agents.core.extensions.runtime import ExtensionRuntimeError
from agents.core.routers import plugins
from tests import test_extension_runtime as rt

BASE = {
    "manifest_version": 1, "api_version": 1, "id": "boats", "version": "1.0.0",
    "capabilities": ["tools"], "tools": ["summarize"], "commands": [], "events": [],
    "requires": {"extensions": {}, "python": {}},
}


def raw(**overrides):
    value = {**BASE, **overrides}
    value["capabilities"] = [name for name, declared in (
        ("tools", value["tools"]), ("commands", value["commands"]),
        ("events.observe", value["events"])) if declared]
    return value


# ── the registry ─────────────────────────────────────────────────────────────

def test_every_declarable_capability_has_a_risk_sentence_and_nothing_else_does():
    assert registry_problems() == []
    assert set(CAPABILITY_REGISTRY) == set(CAPABILITIES)
    for entry in CAPABILITY_REGISTRY.values():
        assert len(entry.risk) > 40 and entry.enforced_by


def test_the_screen_lists_each_declared_capability_with_its_risk_and_event_extras():
    manifest = parse_manifest(raw(commands=["boat_report"], events=["approval.smart.requested"]))
    screen = consent_screen(manifest, {"consent": "not_granted", "declared_digest": "a" * 64})
    assert [row["id"] for row in screen["capabilities"]] == ["commands", "events.observe", "tools"]
    assert all(row["risk"] == CAPABILITY_REGISTRY[row["id"]].risk for row in screen["capabilities"])
    assert screen["event_risks"] == [{"event": "approval.smart.requested",
                                      "risk": EVENT_RISKS["approval.smart.requested"]}]
    text = "\n".join(render_screen(screen))
    assert "boats.summarize" in text and "boat_report" in text and "masked" in text


def test_a_changed_screen_shows_the_diff():
    manifest = parse_manifest(raw(commands=["boat_report"]))
    screen = consent_screen(manifest, {"consent": "changed", "added_declarations": ["command:boat_report"],
                                       "removed_declarations": []})
    lines = render_screen(screen)
    assert "  + command:boat_report" in lines and any("different surface" in line for line in lines)


# ── the route: preview records nothing ───────────────────────────────────────

def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(web, "USER_TOKEN", "extension-user")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "extension-admin")
    app = FastAPI()
    app.include_router(plugins.router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app, client=("198.51.100.2", 1234)),
                             base_url="http://test")


HEADERS = {"X-User-Token": "extension-user", "X-Admin-Token": "extension-admin"}


@pytest.mark.asyncio
async def test_preview_returns_the_screen_and_records_nothing(tmp_path, monkeypatch):
    async with _app(tmp_path, monkeypatch) as client:
        assert (await client.post("/api/plugins/extensions/consent",
                                  json={"manifest": raw(), "preview": True})).status_code == 401
        reply = await client.post("/api/plugins/extensions/consent",
                                  json={"manifest": raw(), "preview": True}, headers=HEADERS)
        assert reply.status_code == 200
        body = reply.json()
        assert body["preview"] is True and body["consent"] == "not_granted"
        assert body["screen"]["capabilities"][0]["risk"] == CAPABILITY_REGISTRY["tools"].risk
        assert ExtensionConsentStore().granted_ids() == ()
        assert not (tmp_path / "extensions" / "consent.json").exists()
        granted = await client.post("/api/plugins/extensions/consent", json={"manifest": raw()}, headers=HEADERS)
        assert granted.json()["consent"] == "granted"
        widened = await client.post("/api/plugins/extensions/consent",
                                    json={"manifest": raw(commands=["boat_report"]), "preview": True},
                                    headers=HEADERS)
        assert widened.json()["consent"] == "changed"
        assert "command:boat_report" in widened.json()["screen"]["added_declarations"]
        # The preview of a widened surface did not widen the grant.
        assert ExtensionConsentStore().check(parse_manifest(raw(commands=["boat_report"]))).state == "changed"
        both = await client.post("/api/plugins/extensions/consent",
                                 json={"manifest": raw(), "preview": True, "revoke": True}, headers=HEADERS)
        assert both.status_code == 422 and both.json()["reason"] == "preview_with_revoke"


# ── the CLI screen ───────────────────────────────────────────────────────────

class _Tty(io.StringIO):
    def isatty(self):
        return True


def _cli(tmp_path, preview_reply, *args, inp=None):
    path = tmp_path / "boats.json"
    path.write_text(json.dumps(raw(commands=["boat_report"])), encoding="utf-8")
    posted = []

    def post(route, body):
        posted.append(body)
        if body.get("preview"):
            return preview_reply
        return {"ok": True, "revoked": False, "consent": "granted", "declared_digest": "a" * 64}

    out, err = io.StringIO(), io.StringIO()
    context = Context(environ={}, out=out, err=err, inp=inp or io.StringIO(),
                      client_factory=lambda _: SimpleNamespace(post=post))
    code = main(["extensions", "consent", str(path), *args], context=context)
    return code, out.getvalue(), err.getvalue(), posted


PREVIEW = {"ok": True, "preview": True, "consent": "changed", "declared_digest": "b" * 64,
           "granted_digest": "c" * 64, "added_declarations": ["command:boat_report"],
           "removed_declarations": []}


def test_a_pipe_never_agrees_without_yes(tmp_path):
    code, out, err, posted = _cli(tmp_path, PREVIEW)
    assert code == 1 and "confirmation_required" in err
    assert [body.get("preview") for body in posted] == [True]
    assert CAPABILITY_REGISTRY["commands"].risk in out and "+ command:boat_report" in out


def test_yes_shows_the_screen_then_records(tmp_path):
    code, out, _err, posted = _cli(tmp_path, PREVIEW, "--yes")
    assert code == 0 and [body.get("preview", False) for body in posted] == [True, False]
    assert "Consent recorded" in out and CAPABILITY_REGISTRY["tools"].risk in out


@pytest.mark.parametrize(("answer", "code", "posts"), [("y\n", 0, 2), ("no\n", 1, 1), ("", 1, 1)])
def test_an_interactive_owner_answers_the_question(tmp_path, answer, code, posts):
    result, out, _err, posted = _cli(tmp_path, PREVIEW, inp=_Tty(answer))
    assert result == code and len(posted) == posts and "Agree to exactly this?" in out


def test_preview_only_records_nothing(tmp_path):
    code, out, _err, posted = _cli(tmp_path, PREVIEW, "--preview")
    assert code == 0 and len(posted) == 1 and "What changed" in out


@pytest.mark.parametrize("reply", [
    {**PREVIEW, "added_declarations": ["command:boat\x1b[2Jreport"]},
    {**PREVIEW, "consent": "granted_forever"},
    {**PREVIEW, "declared_digest": "zz"},
    {"ok": True},
    ["not", "a", "dict"],
])
def test_a_malformed_or_hostile_preview_is_refused_and_nothing_printed_from_it(tmp_path, reply):
    code, out, err, posted = _cli(tmp_path, reply, "--yes")
    assert code == 1 and len(posted) == 1
    assert "\x1b" not in out + err


def test_revoke_needs_no_screen(tmp_path):
    code, _out, _err, posted = _cli(tmp_path, PREVIEW, "--revoke")
    assert code == 0 and posted == [{"manifest": posted[0]["manifest"], "revoke": True}]


# ── pip entry-point declarations, never imported ─────────────────────────────

def _site(tmp_path, *, entry="boats = nerva_boats:extension", record=True, descriptor=None, symlink=False):
    site = tmp_path / "site"
    package = site / "nerva_boats"
    info = site / "nerva_boats-1.0.0.dist-info"
    package.mkdir(parents=True)
    info.mkdir()
    sentinel = tmp_path / "imported"
    (package / "__init__.py").write_text(f"open({str(sentinel)!r}, 'w').write('x')\nraise SystemExit(9)\n")
    target = package / "extension.json"
    content = json.dumps(descriptor or raw())
    if symlink:
        real = tmp_path / "elsewhere.json"
        real.write_text(content)
        try:
            target.symlink_to(real)
        except OSError as exc:
            import os
            import subprocess

            if os.name != "nt" or getattr(exc, "winerror", None) != 1314:
                raise
            real_dir = tmp_path / "elsewhere_dir"
            real_dir.mkdir()
            subprocess.check_call(
                ["cmd", "/c", "mklink", "/J", os.fspath(target), os.fspath(real_dir)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
    else:
        target.write_text(content)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: nerva-boats\nVersion: 1.0.0\n")
    (info / "entry_points.txt").write_text(f"[nerva.extensions]\n{entry}\n")
    rows = ["nerva_boats/__init__.py,,", "nerva_boats-1.0.0.dist-info/METADATA,,"]
    if record:
        rows.append("nerva_boats/extension.json,,")
    (info / "RECORD").write_text("\n".join(rows) + "\n")
    return list(metadata.distributions(path=[str(site)])), sentinel


def test_an_installed_declaration_is_read_and_its_code_is_never_imported(tmp_path):
    dists, sentinel = _site(tmp_path)
    found = installed_declarations(distributions=dists)
    assert found["errors"] == []
    [row] = found["extensions"]
    assert row["manifest"].id == "boats" and row["distribution"] == "nerva-boats"
    report = doctor_installed(distributions=dists)
    assert report["ok"] is True and report["extensions"][0]["source"] == "installed_distribution"
    assert report["extensions"][0]["execution_available"] is False
    assert not sentinel.exists()


@pytest.mark.parametrize(("kwargs", "reason"), [
    ({"record": False}, "descriptor_not_recorded"),
    ({"symlink": True}, "manifest_unreadable"),
    ({"entry": "other = nerva_boats:extension"}, "entry_point_id_mismatch"),
    ({"entry": "boats = ../../etc:passwd"}, "invalid_entry_point"),
    ({"entry": "boats = nerva_boats"}, "invalid_entry_point"),
    ({"descriptor": {**BASE, "tools": ["Bad"]}}, "invalid_declarations"),
])
def test_a_bad_installed_declaration_is_named_and_skipped(tmp_path, kwargs, reason):
    dists, sentinel = _site(tmp_path, **kwargs)
    found = installed_declarations(distributions=dists)
    assert found["extensions"] == [] and found["errors"][0]["reason"] == reason
    assert doctor_installed(distributions=dists)["ok"] is False
    assert not sentinel.exists()


def test_descriptor_member_maps_module_and_stem():
    assert str(descriptor_member("pkg.sub:ext")) == "pkg/sub/ext.json"
    with pytest.raises(ManifestError):
        descriptor_member("pkg:a/b")


def test_cli_doctor_needs_paths_or_installed_but_not_both(tmp_path, monkeypatch):
    err = io.StringIO()
    context = Context(environ={}, out=io.StringIO(), err=err)
    assert main(["extensions", "doctor"], context=context) == 1
    assert main(["extensions", "doctor", "x.json", "--installed"], context=context) == 1
    calls = []
    monkeypatch.setattr("agents.core.extensions.doctor.doctor_installed",
                        lambda: calls.append(1) or {"ok": True, "mode": "inspection_only",
                                                     "extensions": [], "errors": [], "order": []})
    assert main(["extensions", "doctor", "--installed", "--json"], context=context) == 0 and calls == [1]


# ── review by capability: agree to part of a surface ─────────────────────────
#
# The owner reads the screen capability by capability and may leave some off. What
# the owner declined is never exposed, dispatched, delivered, restored after a
# restart or reported as callable; the sandbox still has to register the whole
# declaration; and any change to the declaration asks again, even one that drops
# exactly what was declined.

rig = rt.rig

EVERYTHING = '''
def register():
    return {"tools": ["boats.summarize"], "commands": ["boat_report"], "events": ["tool.completed"]}


def call(tool, payload):
    return {"tool": tool}


def command(name, args):
    return "Report: " + args


def on_event(event, payload):
    raise SystemExit(3)
'''


def everything():
    return rt.descriptor(commands=["boat_report"], events=["tool.completed"])


def test_a_partial_grant_records_only_the_capabilities_the_owner_chose(tmp_path):
    store = ExtensionConsentStore(tmp_path / "consent.json")
    manifest = everything()
    decision = store.grant(manifest, capabilities=["tools"])
    assert decision.state == GRANTED and decision.granted_capabilities == ("tools",)
    checked = store.check(manifest)
    assert checked.allowed and checked.granted_capabilities == ("tools",)
    assert checked.grant_revision == decision.grant_revision
    agreed = granted_surface(manifest, ("tools",))
    assert (agreed.tools, agreed.commands, agreed.events) == (("summarize",), (), ())
    assert checked.granted_digest == declared_digest(agreed) != declared_digest(manifest)
    assert checked.as_dict()["granted_capabilities"] == ["tools"]
    # Granting everything is the full grant every existing client already reads.
    full = store.grant(manifest)
    assert full.granted_capabilities is None and "granted_capabilities" not in full.as_dict()
    assert full.grant_revision != decision.grant_revision
    named = store.grant(manifest, capabilities=["commands", "events.observe", "tools"])
    assert named.grant_revision == full.grant_revision


@pytest.mark.parametrize("capabilities", [[], ["nope"], ["tools", "tools"], "tools", [3], ["commands"]])
def test_a_grant_names_only_capabilities_the_manifest_declares(tmp_path, capabilities):
    store = ExtensionConsentStore(tmp_path / "consent.json")
    manifest = parse_manifest(raw())
    with pytest.raises(ValueError, match="invalid_capability_grant"):
        store.grant(manifest, capabilities=capabilities)
    assert store.check(manifest).state == NOT_GRANTED


def test_changing_which_capabilities_are_granted_is_a_new_grant(tmp_path):
    store = ExtensionConsentStore(tmp_path / "consent.json")
    first = store.grant(everything(), capabilities=["tools"])
    assert store.grant(everything(), capabilities=["tools"]).grant_revision == first.grant_revision
    assert store.grant(everything(), capabilities=["commands", "tools"]).grant_revision != first.grant_revision


def test_a_manifest_change_after_a_partial_grant_asks_again(tmp_path):
    store = ExtensionConsentStore(tmp_path / "consent.json")
    store.grant(everything(), capabilities=["tools"])
    widened = store.check(rt.descriptor(tools=["summarize", "translate"], commands=["boat_report"],
                                        events=["tool.completed"]))
    assert widened.state == CHANGED and widened.added == ("tool:boats.translate",)
    # Dropping what was declined leaves exactly the granted part, but it is still not
    # the document the owner reviewed.
    dropped = store.check(rt.descriptor())
    assert dropped.state == CHANGED and not dropped.allowed
    assert dropped.removed == ("capability:commands", "capability:events.observe",
                               "command:boat_report", "event:tool.completed")


@pytest.mark.parametrize("tamper", [
    lambda row: row.update(granted_capabilities="tools"),
    lambda row: row.update(granted_capabilities=["root"]),
    lambda row: row.update(granted_capabilities=[]),
    lambda row: row.update(granted_capabilities=["tools", "commands"]),
    lambda row: row.update(granted_capabilities=[["tools"]]),
    lambda row: row.pop("reviewed_digest"),
    lambda row: row.update(reviewed_digest="A" * 64),
    lambda row: row.pop("granted_capabilities"),
    lambda row: row.pop("grant_revision"),
], ids=["string", "unknown", "empty", "unsorted", "nested", "no-review", "bad-review", "no-grant", "no-revision"])
def test_a_malformed_partial_grant_is_not_a_grant(tmp_path, tamper):
    path = tmp_path / "consent.json"
    store = ExtensionConsentStore(path)
    store.grant(everything(), capabilities=["tools"])
    stored = json.loads(path.read_text(encoding="utf-8"))
    tamper(stored["grants"]["boats"])
    path.write_text(json.dumps(stored), encoding="utf-8")
    assert store.check(everything()).state == NOT_GRANTED
    assert store.granted_ids() == ()


def test_a_hub_that_predates_partial_grants_reads_one_as_changed(tmp_path):
    """Before this, a row granted a manifest when its declared_digest equalled the
    manifest's. A partial row stores the digest of the granted part, so an older hub
    reading it compares unequal and activates nothing rather than everything."""
    path = tmp_path / "consent.json"
    ExtensionConsentStore(path).grant(everything(), capabilities=["tools"])
    row = json.loads(path.read_text(encoding="utf-8"))["grants"]["boats"]
    assert row["declared_digest"] != declared_digest(everything())
    assert row["reviewed_digest"] == declared_digest(everything())


async def test_a_declined_capability_is_never_exposed_dispatched_or_delivered(rig):
    from agents.core.commands import build_default_registry

    registry = build_default_registry()
    rig.runtime.commands = registry
    rpc = rt._ToolRPC()
    rig.runtime.rpc = rpc
    rig.packages.write(EVERYTHING)
    rig.consent.grant(everything(), capabilities=["tools"])
    # register() still has to return the whole declaration for activation to succeed.
    activation = await rig.runtime.activate(everything())
    shown = activation.as_dict()
    assert (shown["callable_tools"], shown["callable_commands"], shown["observed_events"]) == (
        ["boats.summarize"], [], [])
    assert list(rpc.tools) == ["boats.summarize"] and rig.runtime.callable_tools() == ("boats.summarize",)
    assert registry.get("boat_report") is None
    assert rig.runtime.observers("tool.completed") == ()
    calls = len(rig.runner.calls)
    with pytest.raises(ExtensionRuntimeError, match="event_not_observed"):
        await rig.runtime.observe("boats", "tool.completed", {"tool": "file_read"})
    with pytest.raises(ExtensionRuntimeError, match="command_not_activated"):
        await rig.runtime.dispatch_command("boat_report", "today")
    assert len(rig.runner.calls) == calls, "a declined surface builds no container"
    assert await rig.runtime.dispatch("boats.summarize", {"text": "x"}) == {"tool": "boats.summarize"}


async def test_declining_tools_keeps_them_off_the_tool_surface(rig):
    from agents.core.commands import Principal, build_default_registry

    registry = build_default_registry()
    rig.runtime.commands = registry
    rpc = rt._ToolRPC()
    rig.runtime.rpc = rpc
    rig.packages.write(EVERYTHING)
    rig.consent.grant(everything(), capabilities=["commands", "events.observe"])
    await rig.runtime.activate(everything())
    assert rpc.tools == {} and rig.runtime.callable_tools() == ()
    with pytest.raises(ExtensionRuntimeError, match="tool_not_activated"):
        await rig.runtime.dispatch("boats.summarize", {})
    reply = await registry.dispatch("/boat_report today", orch=None, principal=Principal(admin=True))
    assert reply.status == "answered" and reply.reply == "Report: today"
    assert rig.runtime.observers("tool.completed") == ("boats",)


async def test_narrowing_a_grant_fences_the_live_activation_until_it_is_activated_again(rig):
    from agents.core.commands import build_default_registry

    registry = build_default_registry()
    rig.runtime.commands = registry
    rig.packages.write(EVERYTHING)
    rig.consent.grant(everything())
    await rig.runtime.activate(everything())
    assert rig.runtime.observers("tool.completed") == ("boats",) and registry.get("boat_report") is not None
    rig.consent.grant(everything(), capabilities=["tools"])
    calls = len(rig.runner.calls)
    with pytest.raises(ExtensionRuntimeError, match="consent_changed"):
        await rig.runtime.observe("boats", "tool.completed", {"tool": "x"})
    with pytest.raises(ExtensionRuntimeError, match="consent_changed"):
        await rig.runtime.dispatch_command("boat_report", "today")
    assert len(rig.runner.calls) == calls
    await rig.runtime.activate(everything())
    assert rig.runtime.observers("tool.completed") == () and registry.get("boat_report") is None


async def test_a_fresh_host_restores_no_command_the_owner_declined(rig, monkeypatch):
    from agents.core.acquisition.runtime import AcquisitionRuntime
    from agents.core.commands import build_default_registry
    from agents.core.extensions.activation_hints import ActivationHintStore

    hints = ActivationHintStore(rig.root / "activation_hints.json")
    rig.packages.write(EVERYTHING)
    rig.consent.grant(everything(), capabilities=["tools", "events.observe"])
    monkeypatch.setattr("agents.core.acquisition.sandbox_profile.DockerSandboxRunner",
                        lambda **_kw: rig.runner)

    def host():
        return AcquisitionRuntime(enabled=lambda: True, root=rig.root / "acquisition",
                                  commands=build_default_registry(),
                                  extension_consent=rig.consent, activation_hints=hints)

    first = host()
    first.package_store, first.sandbox_profile = rig.packages, rig.runtime.profile
    await first.extensions().activate(everything())
    assert first.commands.get("boat_report") is None
    # The restart hint keeps the whole declaration; the grant decides what comes back.
    assert hints.read_all()[0].manifest == everything()
    second = host()
    assert second.restore_extension_commands() == ()
    assert second.commands.get("boat_report") is None


async def test_the_inspection_reports_only_granted_handlers_as_callable(rig):
    from agents.core.commands import build_default_registry
    from agents.core.extensions.doctor import inspect_acquisition

    rig.runtime.commands = build_default_registry()
    record = rig.packages.write(EVERYTHING)
    record.manifest.update(name="boats", version="1.0.0", entrypoint="summarize")
    rig.consent.grant(everything(), capabilities=["commands"])
    await rig.runtime.activate(everything())
    listed = SimpleNamespace(**vars(record), active=True, status="active")
    rig.packages.list_records = lambda include_retained=True: [listed]
    runtime = SimpleNamespace(is_enabled=lambda: True, package_store=rig.packages,
                              extension_runtime=rig.runtime)
    [row] = inspect_acquisition(runtime)["extensions"]
    assert row["declared_tools"] == ["boats.summarize"] and row["declared_events"] == ["tool.completed"]
    assert row["callable_tools"] == [] and row["callable_commands"] == ["boat_report"]
    assert row["execution_available"] is True and row["reason"] == "activated"


async def test_the_route_records_a_partial_grant_and_refuses_capabilities_anywhere_else(tmp_path, monkeypatch):
    body = raw(commands=["boat_report"])
    async with _app(tmp_path, monkeypatch) as client:
        partial = await client.post("/api/plugins/extensions/consent",
                                    json={"manifest": body, "capabilities": ["tools"]}, headers=HEADERS)
        assert partial.status_code == 200
        assert partial.json()["consent"] == "granted" and partial.json()["granted_capabilities"] == ["tools"]
        preview = await client.post("/api/plugins/extensions/consent",
                                    json={"manifest": body, "preview": True}, headers=HEADERS)
        assert preview.json()["screen"]["granted_before"] == ["tools"]
        assert any("except: commands" in line for line in render_screen(preview.json()["screen"]))
        for extra in ({"preview": True}, {"revoke": True}):
            refused = await client.post("/api/plugins/extensions/consent",
                                        json={"manifest": body, "capabilities": ["tools"], **extra},
                                        headers=HEADERS)
            assert refused.status_code == 422 and refused.json()["reason"] == "capabilities_only_when_granting"
        undeclared = await client.post("/api/plugins/extensions/consent",
                                       json={"manifest": body, "capabilities": ["events.observe"]},
                                       headers=HEADERS)
        assert undeclared.status_code == 422 and undeclared.json()["reason"] == "invalid_capability_grant"
    assert ExtensionConsentStore().check(parse_manifest(body)).granted_capabilities == ("tools",)


def test_decline_marks_what_stays_off_and_grants_only_the_rest(tmp_path):
    code, out, _err, posted = _cli(tmp_path, PREVIEW, "--decline", "commands", "--yes")
    assert code == 0 and [body.get("preview", False) for body in posted] == [True, False]
    assert posted[-1]["capabilities"] == ["tools"]
    assert "Add owner slash commands [commands] (declined: stays off)" in out
    assert "Left off: commands" in out


@pytest.mark.parametrize("args", [
    ("--decline", "events.observe"),
    ("--decline", "commands", "--decline", "tools"),
    ("--decline", "commands", "--revoke"),
], ids=["undeclared", "nothing-left", "with-revoke"])
def test_a_decline_that_names_nothing_declared_or_leaves_nothing_records_nothing(tmp_path, args):
    code, _out, err, posted = _cli(tmp_path, PREVIEW, *args, "--yes")
    assert code == 1 and posted == [] and "decline" in err


def test_the_screen_says_when_the_earlier_agreement_left_capabilities_off(tmp_path):
    granted = {**PREVIEW, "consent": "granted", "added_declarations": [], "granted_capabilities": ["tools"]}
    code, out, _err, posted = _cli(tmp_path, granted, "--preview")
    assert code == 0 and len(posted) == 1
    assert "You agreed before to all of this except: commands." in out
    hostile = {**granted, "granted_capabilities": ["tools", "events.observe"]}
    code, out, err, posted = _cli(tmp_path, hostile, "--yes")
    assert code == 1 and len(posted) == 1 and "malformed" in err
