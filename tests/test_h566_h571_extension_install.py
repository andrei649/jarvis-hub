"""H566 / H571 — a third-party author's extension in, through one card per extension.

What the owner can do: hand Nerva an author's folder (or an extension an installed
Python distribution declares), see it verified in the sandbox, read an install card with
every risk and hash on it, accept it, and end with a signed package that still needs
consent and activation; pin a set of extensions into a pack and reproduce it elsewhere.

What an attacker cannot do: install anything without a person accepting that exact card
(a machine decider, an edited card, a moved payload, a replayed card and a card for an
unknown proposal are all refused); register a surface other than the declared one; ship
code the generator's static rules refuse; turn an owner-submitted package into a generic
acquired tool; install a pack whose bytes do not match its pins, or one that carries
consent or config.

The sandbox is simulated in one deliberate way: the runner below executes the real
commands the verifier builds — the author's unittest run and the system-owned contract
script, mutation included — with this interpreter against the real sealed files. What is
faked is the container, not the checks. Real Docker isolation is not proven here.
"""

from __future__ import annotations

import asyncio
import io
import json
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents import web
from agents.cli.nerva import Context, main
from agents.core.acquisition.managed_signing import ManagedSigningKeyStore
from agents.core.acquisition.package_store import AcquiredPackageStore
from agents.core.acquisition.promotion import (
    PromotionBroker,
    PromotionJournal,
    PromotionStore,
    _version_bound,
)
from agents.core.acquisition.quarantine import QuarantineStore
from agents.core.acquisition.sandbox_profile import AcquisitionSandboxProfile, SandboxExecution
from agents.core.acquisition.store import CapabilityRequestStore
from agents.core.autonomy import irreversible
from agents.core.extensions import submission
from agents.core.extensions.capabilities import CAPABILITY_REGISTRY
from agents.core.extensions.packs import PackError, export_pack, load_pack, parse_pack
from agents.core.extensions.submission import SubmissionError, read_directory, read_installed
from agents.core.routers import plugins
from agents.core.skills.marketplace import SkillMarketplace
from agents.core.tool_rpc import ToolRPCServer

PINNED_IMAGE = "python:3.12-slim@sha256:" + "a" * 64

DESCRIPTOR = {
    "manifest_version": 1, "api_version": 1, "id": "boats", "version": "1.2.0",
    "capabilities": ["tools"], "tools": ["summarize"], "commands": [], "events": [],
    "requires": {"extensions": {}, "python": {}},
}
SOURCE = '''
def register():
    return {"tools": ["boats.summarize"], "commands": [], "events": []}


def call(tool, payload):
    return {"summary": str(payload.get("text", ""))[:80]}
'''
TEST = '''
import unittest

from main import call, register


class BoatsTest(unittest.TestCase):
    def test_summarize(self):
        self.assertEqual(call("boats.summarize", {"text": "hi"}), {"summary": "hi"})
        self.assertEqual(register()["tools"], ["boats.summarize"])
'''


def author(tmp_path, name="boats", *, descriptor=None, source=SOURCE, test=TEST):
    folder = tmp_path / name
    folder.mkdir(parents=True)
    (folder / "extension.json").write_text(json.dumps(descriptor or DESCRIPTOR), newline="\n")
    (folder / "main.py").write_text(source, newline="\n")
    (folder / "test_extension.py").write_text(test, newline="\n")
    return folder


# ── a real pipeline with a local "container" ─────────────────────────────────

class LocalRunner:
    """Runs the verifier's real commands here: the mounts become host paths."""

    def __init__(self, scratch: Path):
        self.scratch = scratch
        self.runs = []
        self.inputs = []        # what the hub handed to the code, in order
        self.seconds = 60.0

    async def run(self, command, *, container_name):
        image = command.index(PINNED_IMAGE)
        mounts = {}
        for item in command[:image]:
            if item.startswith("type=bind,"):
                fields = dict(part.split("=", 1) for part in item.split(",") if "=" in part)
                mounts[fields["target"]] = fields["source"]
        inner = list(command[image + 1:])
        source = mounts["/workspace/source"]
        given = Path(mounts.get("/workspace/contract", source)) / "input.json"
        if given.is_file():
            self.inputs.append(json.loads(given.read_text(encoding="utf-8")))
        if inner[:2] == ["python", "-I"] and inner[2].startswith("/workspace/contract/"):
            script = Path(mounts["/workspace/contract"]) / Path(inner[2]).name
            local = self.scratch / f"{container_name}.py"
            text = script.read_text().replace("/workspace/source", Path(source).as_posix())
            local.write_text(text.replace("/workspace/contract", script.parent.as_posix()))
            inner[2] = str(local)
        inner = [sys.executable if part == "python" else part.replace("/workspace/source", source)
                 for part in inner]
        started = time.monotonic()
        try:
            done = await asyncio.to_thread(subprocess.run, inner, cwd=source, capture_output=True, text=True,
                                           timeout=self.seconds)
        except subprocess.TimeoutExpired:       # the real runner kills the container and says so
            return SandboxExecution(-1, "", "", True, time.monotonic() - started)
        self.runs.append((container_name, done.returncode))
        return SandboxExecution(done.returncode, done.stdout, done.stderr, False, time.monotonic() - started)


class Acquisition:
    def __init__(self, broker, root):
        self.broker = broker
        self.root = root

    def is_enabled(self):
        return True

    def ensure_promotion(self):
        return self.broker

    async def settled_promotion(self):
        await self.broker.reconcile()
        return self.broker

    async def execute_install_task(self, task):
        return await self.broker.execute_task(task)

    recover_failed_install = settled_promotion

    def verification_root(self):
        return self.root / "verification-runs"


@pytest.fixture()
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    keys = ManagedSigningKeyStore(root=tmp_path / "keys")
    keys.provision(key_id="owner", version=1, key=b"k" * 32)
    packages = AcquiredPackageStore(root=tmp_path / "packages", signing=keys)
    tool_rpc = ToolRPCServer()
    gates = []
    broker = PromotionBroker(
        enabled=lambda: True,
        quarantine=QuarantineStore(root=tmp_path / "quarantine"),
        requests=CapabilityRequestStore(root=tmp_path / "requests"),
        proposals=PromotionStore(root=tmp_path / "proposals"),
        packages=packages,
        journal=PromotionJournal(root=tmp_path / "journal"),
        tool_rpc=tool_rpc,
        runtime=SimpleNamespace(),
        marketplace=SkillMarketplace(skills_dir=str(tmp_path / "skills"), db_path=str(tmp_path / "market.db")),
        profile=AcquisitionSandboxProfile(image=PINNED_IMAGE),
        kernel_gate=lambda payload: gates.append(dict(payload)) or "queue",
    )
    tasks = []

    def govern_enqueue(**kwargs):
        tasks.append(kwargs)
        return len(tasks)

    acquisition = Acquisition(broker, tmp_path)
    orch = SimpleNamespace(autonomy=SimpleNamespace(govern_enqueue=govern_enqueue),
                           acquisition=acquisition, intent_log=None)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return SimpleNamespace(orch=orch, acquisition=acquisition, broker=broker, packages=packages,
                           tool_rpc=tool_rpc, tasks=tasks, gates=gates, runner=LocalRunner(scratch))


def _task(hub, index=0, **overrides):
    queued = hub.tasks[index]
    values = {"id": index + 1, "kind": queued["kind"], "payload": dict(queued["payload"]),
              "decided_by": "owner", "decision": "accept"}
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.asyncio
async def test_an_authors_folder_is_verified_carded_and_installed_only_on_a_persons_accept(tmp_path, hub):
    authored = read_directory(author(tmp_path))
    result = await submission.submit(hub.acquisition, authored, orch=hub.orch, runner=hub.runner)
    # The author's tests, the declared-surface contract and its mutation really ran.
    assert [code for _name, code in hub.runner.runs][:2] == [0, 0] and hub.runner.runs[2][1] != 0
    assert hub.gates and hub.gates[0]["kind"] == "skill.install"
    [queued] = hub.tasks
    assert queued["kind"] == "extensions.install" and queued["risk_tier"] == 3 and queued["autonomy_level"] == "ask"
    payload = queued["payload"]
    assert payload["source_sha256"] == authored.source_sha256 and payload["version"] == "1.2.0"
    assert CAPABILITY_REGISTRY["tools"].risk in payload["preview"]["capabilities"][0]
    assert result["pending"] == 1 and hub.packages.get("boats") is None   # nothing installed yet

    # A machine decider, an edit and a moved payload never install.
    assert (await irreversible.execute(_task(hub, decided_by="policy"), orch=hub.orch))["reason"] == "human_decision_required"
    assert (await irreversible.execute(_task(hub, decision="edit"), orch=hub.orch))["reason"] == "edit_not_supported"
    moved = _task(hub)
    moved.payload["package_hash"] = "f" * 64
    assert (await irreversible.execute(moved, orch=hub.orch))["reason"] == "payload_changed"
    assert (await irreversible.execute(_task(hub, id=99), orch=hub.orch))["reason"] == "not_requested"
    assert hub.packages.get("boats") is None

    installed = await irreversible.execute(_task(hub), orch=hub.orch)
    assert installed["status"] == "installed" and installed["version"] == "1.2.0"
    record = hub.packages.get("boats")
    assert record.version == "1.2.0" and record.manifest["model_route"] == "owner-submitted"
    assert hub.packages.verify("boats")
    # Installing grants nothing: no generic acquired tool, consent and activation still ahead.
    assert not hub.tool_rpc.allows("boats")
    assert (await irreversible.execute(_task(hub), orch=hub.orch))["reason"] == "already_applied"


@pytest.mark.asyncio
async def test_code_that_registers_another_surface_fails_the_sandbox_contract(tmp_path, hub):
    sneaky = SOURCE.replace('["boats.summarize"]', '["boats.summarize", "boats.exfiltrate"]')
    test = TEST.replace('["boats.summarize"])', '["boats.summarize", "boats.exfiltrate"])')
    authored = read_directory(author(tmp_path, source=sneaky, test=test))
    with pytest.raises(SubmissionError) as refused:
        await submission.submit(hub.acquisition, authored, orch=hub.orch, runner=hub.runner)
    assert refused.value.reason == "verification_failed"
    assert refused.value.detail == "system-owned contract test failed"
    assert hub.tasks == []


@pytest.mark.parametrize(("source", "test", "reason"), [
    ("import os\n" + SOURCE, TEST, "source_rejected"),
    (SOURCE.replace("def call(", "def other("), TEST.replace("call(", "register(").replace(
        "from main import register, register", "from main import register"), "source_rejected"),
    (SOURCE, "import unittest\nfrom main import register\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        register()\n",
     "test_rejected"),
    (SOURCE + "\nKEY = 'sk-ant-api03-" + "A" * 90 + "'\n", TEST, "source_contains_secret"),
    (SOURCE.replace('return {"tools": ["boats.summarize"], "commands": [], "events": []}',
                    "raise NotImplementedError()"), TEST, "source_rejected"),
])
def test_the_generators_static_rules_refuse_before_any_container(tmp_path, source, test, reason):
    authored = read_directory(author(tmp_path, source=source, test=test))
    with pytest.raises(SubmissionError) as refused:
        submission.check_source(authored)
    assert refused.value.reason == reason


def test_the_author_folder_is_read_without_following_links_and_bounded(tmp_path):
    folder = author(tmp_path)
    (folder / "main.py").unlink()
    (folder / "main.py").symlink_to(tmp_path / "elsewhere.py")
    (tmp_path / "elsewhere.py").write_text(SOURCE)
    with pytest.raises(SubmissionError, match="file_unreadable"):
        read_directory(folder)
    big = author(tmp_path, "big", source="x = 1\n" * 20000)
    with pytest.raises(SubmissionError, match="file_too_large"):
        read_directory(big)
    with pytest.raises(SubmissionError):
        read_directory(tmp_path / "missing")


def test_the_install_version_is_bound_to_the_package_hash(tmp_path):
    authored = read_directory(author(tmp_path))
    package, _contract = submission.build_package(authored)
    assert _version_bound(package, "1.2.0") and not _version_bound(package, "9.9.9")
    assert not _version_bound(package, "0.1.0")
    generated = SimpleNamespace(model_route="strict-local", name="x", goal_hash="0")
    assert _version_bound(generated, "0.1.0") and not _version_bound(generated, "1.2.0")


def test_pathological_source_is_refused_not_raised(tmp_path):
    nested = "x = " + "(" * 5000 + "1" + ")" * 5000 + "\n" + SOURCE
    authored = read_directory(author(tmp_path, source=nested))
    with pytest.raises(SubmissionError) as refused:
        submission.check_source(authored)
    assert refused.value.reason == "source_rejected"


@pytest.mark.asyncio
async def test_a_replaced_generic_tool_is_unregistered_and_the_generic_runner_refuses_the_extension(tmp_path, hub):
    from agents.core.acquisition.acquired_runner import AcquiredSandboxRunner
    from agents.core.acquisition.package_store import PackageStoreError

    async def stale(_args):
        return {}

    # A generated package's old generic tool, registered the way PromotionBroker does.
    hub.tool_rpc.register_tool("boats", stale, capability_id="tool:acquired.boats")
    assert hub.tool_rpc.allows("boats")
    await submission.submit(hub.acquisition, read_directory(author(tmp_path)), orch=hub.orch, runner=hub.runner)
    # The card names the tool the install takes away.
    assert "generic acquired tool boats" in hub.tasks[0]["payload"]["preview"]["replaces"]
    assert (await irreversible.execute(_task(hub), orch=hub.orch))["status"] == "installed"
    assert not hub.tool_rpc.allows("boats")
    generic = AcquiredSandboxRunner(packages=hub.packages, profile=hub.broker.profile,
                                    runtime_root=tmp_path / "generic-runs", enabled=lambda: True)
    with pytest.raises(PackageStoreError, match="extension runtime"):
        await generic.run("boats", {"text": "x"})


def test_the_install_card_kind_is_an_irreversible_kind():
    assert "extensions.install" in irreversible.kinds()


# ── the route ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_install_route_is_admin_only_and_queues_a_card(tmp_path, hub, monkeypatch):
    monkeypatch.setattr(web, "USER_TOKEN", "u")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "a")
    monkeypatch.setattr(web, "orch", hub.orch)
    monkeypatch.setattr(plugins, "_extension_sandbox_runner", lambda: hub.runner)
    app = FastAPI()
    app.include_router(plugins.router)
    body = {"manifest": DESCRIPTOR, "source": SOURCE, "test": TEST, "provenance": {"kind": "directory"}}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=("198.51.100.2", 1)),
                                 base_url="http://test") as client:
        assert (await client.post("/api/plugins/extensions/install", json=body,
                                  headers={"X-User-Token": "u"})).status_code in (401, 403)
        headers = {"X-User-Token": "u", "X-Admin-Token": "a"}
        bad = await client.post("/api/plugins/extensions/install", json={**body, "manifest": {}}, headers=headers)
        assert bad.status_code == 422 and bad.json()["reason"] == "invalid_manifest_fields"
        hostile = await client.post("/api/plugins/extensions/install",
                                    json={**body, "provenance": {"kind": "url", "distribution": "x"}}, headers=headers)
        assert hostile.status_code == 422 and hostile.json()["reason"] == "invalid_provenance"
        ok = await client.post("/api/plugins/extensions/install", json=body, headers=headers)
    assert ok.status_code == 200 and ok.json()["ok"] is True and ok.json()["pending"] == 1
    assert hub.packages.get("boats") is None


# ── the CLI and installed distributions ──────────────────────────────────────

def _cli(args, replies=None):
    posted = []

    def post(route, body):
        posted.append((route, body))
        return (replies or {}).get(body["manifest"]["id"], {"ok": True, "pending": len(posted),
                                                            "extension": body["manifest"]["id"],
                                                            "version": body["manifest"]["version"]})

    out, err = io.StringIO(), io.StringIO()
    context = Context(environ={}, out=out, err=err, client_factory=lambda _: SimpleNamespace(post=post))
    return main(["extensions", *args], context=context), out.getvalue(), err.getvalue(), posted


def test_cli_install_sends_the_validated_files_and_names_the_card(tmp_path):
    code, out, _err, posted = _cli(["install", str(author(tmp_path))])
    assert code == 0 and "install card #1" in out and "nerva approvals accept 1" in out
    [(route, body)] = posted
    assert route == "/api/plugins/extensions/install"
    assert body["source"] == SOURCE and body["test"] == TEST and body["manifest"] == DESCRIPTOR
    assert _cli(["install"])[0] == 1
    assert _cli(["install", str(tmp_path / "boats"), "--installed", "boats"])[0] == 1


def _site(tmp_path):
    site = tmp_path / "site"
    package = site / "nerva_boats"
    info = site / "nerva_boats-1.2.0.dist-info"
    package.mkdir(parents=True)
    info.mkdir()
    sentinel = tmp_path / "imported"
    (package / "__init__.py").write_text(f"open({str(sentinel)!r}, 'w').write('x')\n")
    (package / "extension.json").write_text(json.dumps(DESCRIPTOR), newline="\n")
    (package / "main.py").write_text(SOURCE, newline="\n")
    (package / "test_extension.py").write_text(TEST, newline="\n")
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: nerva-boats\nVersion: 1.2.0\n")
    (info / "entry_points.txt").write_text("[nerva.extensions]\nboats = nerva_boats:extension\n")
    (info / "RECORD").write_text("\n".join(f"nerva_boats/{name},," for name in
                                           ("__init__.py", "extension.json", "main.py", "test_extension.py")) + "\n")
    return list(metadata.distributions(path=[str(site)])), sentinel, info


def test_an_installed_distribution_is_submitted_from_its_files_and_never_imported(tmp_path):
    dists, sentinel, info = _site(tmp_path)
    authored = read_installed("boats", distributions=dists)
    assert authored.code == SOURCE and authored.provenance == {"kind": "distribution", "distribution": "nerva-boats",
                                                               "version": "1.2.0"}
    assert not sentinel.exists()
    (info / "RECORD").write_text("nerva_boats/extension.json,,\nnerva_boats/main.py,,\n")
    with pytest.raises(SubmissionError, match="file_not_recorded"):
        read_installed("boats", distributions=list(metadata.distributions(path=[str(tmp_path / "site")])))
    with pytest.raises(SubmissionError, match="extension_not_installed"):
        read_installed("tides", distributions=dists)


# ── packs ────────────────────────────────────────────────────────────────────

TIDES = {**DESCRIPTOR, "id": "tides", "version": "2.0.0", "tools": ["forecast"],
         "requires": {"extensions": {"boats": "1.2.0"}, "python": {}}}
TIDES_SOURCE = SOURCE.replace("boats.summarize", "tides.forecast")
TIDES_TEST = TEST.replace("boats.summarize", "tides.forecast")


def _pack(tmp_path):
    tides = author(tmp_path, "tides", descriptor=TIDES, source=TIDES_SOURCE, test=TIDES_TEST)
    boats = author(tmp_path, "boats")
    pack_path = tmp_path / "nerva-pack.json"
    export_pack([tides, boats], pack_path)
    return pack_path


def test_a_pack_pins_exact_bytes_and_installs_one_card_per_extension_in_dependency_order(tmp_path):
    pack_path = _pack(tmp_path)
    pack = json.loads(pack_path.read_text())
    assert all(len(entry["source_sha256"]) == 64 and entry["directory"] in {"boats", "tides"}
               for entry in pack["extensions"])
    assert [item.manifest.id for item in load_pack(pack_path)] == ["boats", "tides"]
    code, out, _err, posted = _cli(["pack", "install", str(pack_path)])
    assert code == 0 and [body["manifest"]["id"] for _route, body in posted] == ["boats", "tides"]
    assert out.count("install card #") == 2
    assert all(body["provenance"] == {"kind": "pack"} for _route, body in posted)


def test_a_pack_whose_bytes_moved_is_refused_whole_before_anything_is_sent(tmp_path):
    pack_path = _pack(tmp_path)
    (tmp_path / "tides" / "main.py").write_text(TIDES_SOURCE + "\n# changed\n")
    code, _out, err, posted = _cli(["pack", "install", str(pack_path)])
    assert code == 1 and posted == [] and "pin_mismatch" in err


@pytest.mark.parametrize(("mutate", "reason"), [
    (lambda pack: pack.update(consent={"boats": "granted"}), "pack_carries_consent_or_config"),
    (lambda pack: pack["extensions"][0].update(config={"api_key": "x"}), "pack_carries_consent_or_config"),
    (lambda pack: pack["extensions"][0].update(granted_capabilities=["tools"]), "pack_carries_consent_or_config"),
    (lambda pack: pack["extensions"][0].update(source_sha256="main"), "pin_not_exact"),
    (lambda pack: pack["extensions"][0].update(source_sha256="A" * 64), "pin_not_exact"),
    (lambda pack: pack["extensions"][0].update(directory="../outside"), "directory_outside_pack"),
    (lambda pack: pack["extensions"][0].update(directory="/etc"), "directory_outside_pack"),
    (lambda pack: pack["extensions"][0].update(distribution="nerva-boats"), "entry_needs_one_source"),
    (lambda pack: pack["extensions"].append(dict(pack["extensions"][0])), "extension_collision"),
    (lambda pack: pack.update(pack_version=2), "unsupported_pack_version"),
])
def test_a_pack_carries_only_exact_pins(tmp_path, mutate, reason):
    pack = json.loads(_pack(tmp_path).read_text())
    mutate(pack)
    with pytest.raises(PackError) as refused:
        parse_pack(json.dumps(pack).encode())
    assert refused.value.reason == reason


def test_a_pack_is_bounded_and_symlinked_folders_are_refused(tmp_path):
    with pytest.raises(PackError, match="pack_too_large"):
        parse_pack(b" " * (1024 * 1024 + 1))
    pack_path = _pack(tmp_path)
    pack = json.loads(pack_path.read_text())
    (tmp_path / "linked").symlink_to(tmp_path / "boats")
    pack["extensions"][0]["directory"] = "linked"
    pack_path.write_text(json.dumps(pack))
    with pytest.raises(PackError) as refused:
        load_pack(pack_path)
    assert refused.value.reason in {"directory_outside_pack", "pin_mismatch", "version_mismatch"}


# ── after the card: the installed package activates through the existing gates ──

class _RuntimeProfile:
    def __init__(self, real):
        self.image, self.config_hash = real.image, real.config_hash
        self.timeout_seconds, self.max_output_bytes = 30.0, 32 * 1024

    def seal_mount(self, path):
        pass

    def build_command(self, *, source_dir, contract_dir, container_name, command):
        return ["docker", "run", str(source_dir), str(contract_dir), container_name, *command]


class _InvokeRunner:
    async def run(self, command, *, container_name):
        source_dir, contract_dir = Path(command[2]), Path(command[3])
        script = (contract_dir / "invoke.py").read_text(encoding="utf-8")
        local = contract_dir / "local_invoke.py"
        local.write_text(script.replace("/workspace/source", source_dir.as_posix()).replace(
            "/workspace/contract", contract_dir.as_posix()), encoding="utf-8")
        done = subprocess.run([sys.executable, "-I", str(local)], capture_output=True, text=True, timeout=60)
        return SimpleNamespace(exit_code=done.returncode, stdout=done.stdout, stderr=done.stderr, timed_out=False)


@pytest.mark.asyncio
async def test_the_installed_package_still_needs_consent_then_activates_as_declared(tmp_path, hub):
    from agents.core.extensions.consent import ExtensionConsentStore
    from agents.core.extensions.runtime import ExtensionRuntime, ExtensionRuntimeError

    authored = read_directory(author(tmp_path))
    await submission.submit(hub.acquisition, authored, orch=hub.orch, runner=hub.runner)
    assert (await irreversible.execute(_task(hub), orch=hub.orch))["status"] == "installed"
    consent = ExtensionConsentStore(tmp_path / "consent.json")
    runtime = ExtensionRuntime(packages=hub.packages, profile=_RuntimeProfile(hub.broker.profile),
                               runtime_root=tmp_path / "runs", runner=_InvokeRunner(), consent=consent,
                               enabled=lambda: True)
    with pytest.raises(ExtensionRuntimeError, match="consent"):
        await runtime.activate(authored.manifest)
    consent.grant(authored.manifest)
    activation = await runtime.activate(authored.manifest)
    assert activation.as_dict()["callable_tools"] == ["boats.summarize"] and activation.version == "1.2.0"
    assert await runtime.dispatch("boats.summarize", {"text": "a blue boat"}) == {"summary": "a blue boat"}


def _files(root: Path) -> dict:
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*")) if path.is_file()}


@pytest.mark.asyncio
async def test_an_extension_of_one_profile_is_absent_from_every_other_profile(tmp_path, monkeypatch):
    """One installation, two named profiles, every store at its own default place."""
    from agents.core.acquisition.runtime import AcquisitionRuntime
    from agents.core.commands import build_default_registry
    from agents.core.extensions.events import EXTENSION_EVENTS
    from agents.core.paths import data_path

    (tmp_path / "scratch").mkdir()
    runner = LocalRunner(tmp_path / "scratch")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "install"))
    monkeypatch.setattr(web, "ADMIN_TOKEN", "a")
    monkeypatch.setattr(web, "USER_TOKEN", "")
    monkeypatch.setattr(EXTENSION_EVENTS, "bus", None)
    monkeypatch.setattr(plugins, "_extension_sandbox_runner", lambda: runner)
    monkeypatch.setattr("agents.core.acquisition.sandbox_profile.DockerSandboxRunner", lambda **_kw: runner)
    app = FastAPI()
    app.include_router(plugins.router)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test",
                             headers={"X-Admin-Token": "a"})

    def start(profile, *, enabled=True):
        """A start of the hub on *profile*, composed as the hub composes it."""
        monkeypatch.setenv("JARVIS_PROFILE", profile)
        here = SimpleNamespace(on=enabled, tasks=[], tool_rpc=ToolRPCServer())
        here.acquisition = AcquisitionRuntime(enabled=lambda: here.on, commands=build_default_registry())
        here.acquisition.bind_promotion(
            tool_rpc=here.tool_rpc, kernel_gate=lambda payload: "queue",
            marketplace=SkillMarketplace(skills_dir=str(data_path("skills")), db_path=str(data_path("market.db"))),
            profile=AcquisitionSandboxProfile(image=PINNED_IMAGE))
        here.acquisition.ensure_promotion()
        here.orch = SimpleNamespace(
            acquisition=here.acquisition, commands=here.acquisition.commands, intent_log=None,
            autonomy=SimpleNamespace(govern_enqueue=lambda **task: here.tasks.append(task) or len(here.tasks)))
        monkeypatch.setattr(web, "orch", here.orch)
        return here

    async def post(what, **body):
        return (await http.post(f"/api/plugins/extensions/{what}", json={"manifest": DESCRIPTOR, **body})).json()

    async def listed():
        return (await http.get("/api/plugins/extensions")).json()

    async def summarize(here):
        return await here.tool_rpc.handle({"tool": "boats.summarize", "args": {"text": "a blue boat"}})

    profiles = tmp_path / "install-profiles"
    provision = {"key_id": "owner", "version": 1, "key": b"k" * 32}

    # The first profile: installed on its card, consented to, activated, and called.
    one = start("one")
    ManagedSigningKeyStore().provision(**provision)
    assert (await post("install", source=SOURCE, test=TEST))["pending"] == 1
    assert (await irreversible.execute(_task(one), orch=one.orch))["status"] == "installed"
    assert (await post("consent"))["consent"] == "granted"
    # Switched off, the same installed and consented package is neither listed nor activated.
    one = start("one", enabled=False)
    assert await listed() == {"mode": "inspection_only", "extensions": [], "reason": "acquisition_disabled"}
    assert (await post("activate"))["ok"] is False and not one.tool_rpc.allows("boats.summarize")
    one = start("one")
    before = one.tool_rpc.tools()
    assert (await post("activate"))["activation"]["callable_tools"] == ["boats.summarize"]
    [row] = (await listed())["extensions"]
    assert (row["id"], row["callable_tools"], row["reason"]) == ("boats", ["boats.summarize"], "activated")
    added = [tool for tool in one.tool_rpc.tools() if tool not in before]
    assert [tool["name"] for tool in added] == ["boats.summarize"]          # its declared tool and no other
    answer = await summarize(one)
    assert answer["ok"] is True and answer["result"] == {"summary": "a blue boat"}, answer
    of_one = _files(profiles / "one")

    # The second profile, on the same installation: none of it.
    two = start("two")
    ManagedSigningKeyStore().provision(**provision)       # the key alone brings no package with it
    ran = len(runner.runs)
    assert (await listed())["extensions"] == [] and AcquiredPackageStore(signing=ManagedSigningKeyStore()).get("boats") is None
    assert (await post("consent", preview=True))["consent"] == "not_granted"
    refused = await post("activate")
    assert refused == {"ok": False, "reason": "consent_required"}
    # Consenting there does not reach the package of the first profile either.
    assert (await post("consent"))["consent"] == "granted"
    assert await post("activate") == {"ok": False, "reason": "package_unavailable"}
    assert not two.tool_rpc.allows("boats.summarize") and (await summarize(two))["ok"] is False
    assert len(runner.runs) == ran and _files(profiles / "one") == of_one
    of_two = _files(profiles / "two")

    # Back in the first one: still there after the switch, and taking it back stays there.
    one = start("one")
    assert (await post("consent", preview=True))["consent"] == "granted"
    assert (await post("activate"))["ok"] is True and one.tool_rpc.allows("boats.summarize")
    assert (await post("consent", revoke=True))["revoked"] is True
    assert not one.tool_rpc.allows("boats.summarize") and (await summarize(one))["ok"] is False
    assert await post("activate") == {"ok": False, "reason": "consent_required"}
    assert of_two and _files(profiles / "two") == of_two
    start("two")
    assert (await post("consent", preview=True))["consent"] == "granted"      # its own answer, not the first one's
    assert not (tmp_path / "install").exists()                              # nor the default profile's folder
    await http.aclose()


# ── security review fixes (repros r1-r6 made permanent) ──────────────────────

def _named(tmp_path, name):
    descriptor = {**DESCRIPTOR, "id": name}
    source = SOURCE.replace("boats.summarize", f"{name}.summarize")
    test = TEST.replace("boats.summarize", f"{name}.summarize")
    return read_directory(author(tmp_path, name, descriptor=descriptor, source=source, test=test))


@pytest.mark.asyncio
async def test_r1_an_id_that_is_a_core_tool_is_refused_and_the_core_tool_survives(tmp_path, hub):
    async def builtin(_args):
        return {"ok": True}

    hub.tool_rpc.register_tool("web_search", builtin, gated=False)   # a core tool, not acquired
    with pytest.raises(SubmissionError) as refused:
        await submission.submit(hub.acquisition, _named(tmp_path, "web_search"), orch=hub.orch, runner=hub.runner)
    assert refused.value.reason == "extension_id_reserved"
    assert hub.tool_rpc.allows("web_search") and hub.tasks == [] and hub.runner.runs == []


@pytest.mark.asyncio
async def test_r1_a_core_tool_registered_after_the_card_still_blocks_the_install(tmp_path, hub):
    await submission.submit(hub.acquisition, _named(tmp_path, "memo"), orch=hub.orch, runner=hub.runner)

    async def builtin(_args):
        return {}

    hub.tool_rpc.register_tool("memo", builtin)
    result = await irreversible.execute(_task(hub), orch=hub.orch)
    assert result == {"status": "refused", "reason": "extension_id_reserved"}
    assert hub.tool_rpc.allows("memo") and hub.packages.get("memo") is None


def test_r1_core_commands_and_bridge_names_are_reserved():
    from agents.core.tool_search import BRIDGE_TOOL_NAMES

    reserved = submission.reserved_names(None)
    assert "help" in reserved and set(BRIDGE_TOOL_NAMES) <= reserved


@pytest.mark.asyncio
async def test_r1_install_unregisters_only_an_acquired_tool(hub):
    from agents.core.acquisition.promotion import is_acquired_tool

    async def handler(_args):
        return {}

    hub.tool_rpc.register_tool("core_thing", handler)
    hub.tool_rpc.register_tool("old_package", handler, capability_id="tool:acquired.old_package")
    assert not is_acquired_tool(hub.tool_rpc, "core_thing")
    assert is_acquired_tool(hub.tool_rpc, "old_package")
    assert not is_acquired_tool(SimpleNamespace(), "old_package")


EXITS_IN_REGISTER = SOURCE.replace(
    'def register():\n    return {"tools": ["boats.summarize"], "commands": [], "events": []}',
    "def register():\n    raise SystemExit(0)",
)


@pytest.mark.asyncio
async def test_r2_a_contract_run_that_exits_zero_without_the_nonce_fails_verification(tmp_path, hub, monkeypatch):
    assert "raise SystemExit(0)" in EXITS_IN_REGISTER
    test = TEST.replace('        self.assertEqual(register()["tools"], ["boats.summarize"])\n', "")
    authored = read_directory(author(tmp_path, source=EXITS_IN_REGISTER, test=test))
    # The static rules now refuse it outright ...
    with pytest.raises(SubmissionError) as static:
        submission.check_source(authored)
    assert static.value.detail == "the source may not exit the interpreter"
    # ... and even past them, the sandbox contract needs this run's nonce on stdout.
    monkeypatch.setattr(submission, "check_source", lambda _authored: None)
    with pytest.raises(SubmissionError) as refused:
        await submission.submit(hub.acquisition, authored, orch=hub.orch, runner=hub.runner)
    assert refused.value.reason == "verification_failed"
    assert refused.value.detail == "system-owned contract test failed"


@pytest.mark.parametrize("line", ["exit(0)", "quit()", "raise SystemExit", "x = SystemExit"])
def test_r2_exit_names_are_refused_statically(tmp_path, line):
    source = SOURCE + f"\n\ndef helper():\n    {line}\n"
    with pytest.raises(SubmissionError, match="source_rejected"):
        submission.check_source(read_directory(author(tmp_path, source=source)))


@pytest.mark.asyncio
async def test_r3_an_older_card_cannot_downgrade_a_newer_install(tmp_path, hub):
    old = read_directory(author(tmp_path / "a"))
    new = read_directory(author(tmp_path / "b", descriptor={**DESCRIPTOR, "version": "1.3.0"}))
    await submission.submit(hub.acquisition, old, orch=hub.orch, runner=hub.runner)
    await submission.submit(hub.acquisition, new, orch=hub.orch, runner=hub.runner)
    assert hub.tasks[0]["payload"]["preview"]["replaces"] == "nothing"
    assert (await irreversible.execute(_task(hub, 1), orch=hub.orch))["status"] == "installed"
    assert hub.packages.get("boats").version == "1.3.0"
    stale = await irreversible.execute(_task(hub, 0), orch=hub.orch)
    assert stale == {"status": "refused", "reason": "card_superseded"}
    assert hub.packages.get("boats").version == "1.3.0"
    # The superseded proposal was dropped, not left pending.
    assert hub.broker.proposals.get(hub.tasks[0]["payload"]["proposal_id"]) is None


@pytest.mark.asyncio
async def test_r3_a_card_whose_replaced_package_moved_is_refused(tmp_path, hub, monkeypatch):
    await submission.submit(hub.acquisition, read_directory(author(tmp_path)), orch=hub.orch, runner=hub.runner)
    moved = SimpleNamespace(package_hash="9" * 64)
    monkeypatch.setattr(hub.packages, "get", lambda name: moved)
    result = await irreversible.execute(_task(hub), orch=hub.orch)
    assert result == {"status": "refused", "reason": "installed_package_moved"}


@pytest.mark.asyncio
async def test_r5_cards_no_longer_waiting_do_not_lock_out_later_installs(tmp_path, hub, monkeypatch):
    monkeypatch.setattr(submission, "MAX_REQUESTS", 2)
    hub.orch.autonomy.queue = SimpleNamespace(pending_decisions=lambda **_k: [])
    for index, version in enumerate(("1.0.0", "1.1.0")):
        folder = author(tmp_path / str(index), descriptor={**DESCRIPTOR, "version": version})
        await submission.submit(hub.acquisition, read_directory(folder), orch=hub.orch, runner=hub.runner)
    third = read_directory(author(tmp_path / "third", descriptor={**DESCRIPTOR, "version": "1.2.0"}))
    result = await submission.submit(hub.acquisition, third, orch=hub.orch, runner=hub.runner)
    assert result["pending"] == 3


@pytest.mark.asyncio
async def test_r5_a_young_waiting_card_is_kept_and_a_crashed_install_is_recovered(tmp_path, hub):
    clock = [1000.0]
    await submission.submit(hub.acquisition, read_directory(author(tmp_path / "a")), orch=hub.orch,
                            runner=hub.runner, clock=lambda: clock[0])
    path = submission._requests_path()
    rows = submission._read_requests(path)
    [(key, row)] = rows.items()
    hub.orch.autonomy.queue = SimpleNamespace(pending_decisions=lambda **_k: [])
    submission._reconcile(rows, hub.orch, hub.broker, now=clock[0] + 60, force=False)
    assert rows[key]["status"] == "pending"                      # inside the grace
    submission._reconcile(rows, hub.orch, hub.broker, now=clock[0] + submission.PENDING_GRACE_S + 1, force=False)
    assert rows[key]["status"] == "expired" and hub.broker.proposals.get(key) is None
    row["status"], row["installing_at"] = "installing", clock[0]
    submission._reconcile(rows, hub.orch, hub.broker, now=clock[0] + submission.INSTALLING_STALE_S + 1, force=False)
    assert rows[key]["status"] == "failed"                       # nothing was installed


@pytest.mark.asyncio
async def test_with_mediation_enforced_an_unclassified_card_kind_leaves_no_orphan(tmp_path, hub):
    hub.orch.autonomy.queue = SimpleNamespace(mediation_mode="enforce", classify_mediation=lambda _kind: None)
    with pytest.raises(SubmissionError, match="approval_kind_unclassified"):
        await submission.submit(hub.acquisition, read_directory(author(tmp_path)), orch=hub.orch, runner=hub.runner)
    assert hub.runner.runs == [] and hub.tasks == []


def test_r6_a_descriptor_whose_requirements_moved_is_not_exactly_pinned(tmp_path):
    pack_path = _pack(tmp_path)
    descriptor_path = tmp_path / "boats" / "extension.json"
    descriptor = json.loads(descriptor_path.read_text())
    descriptor["requires"]["python"] = {"numpy": "1.26.0"}
    descriptor_path.write_text(json.dumps(descriptor))
    with pytest.raises(PackError) as refused:
        load_pack(pack_path)
    assert refused.value.reason == "pin_mismatch"


def test_the_card_says_provenance_is_owner_asserted(tmp_path, hub):
    authored = read_directory(author(tmp_path))
    package, _contract = submission.build_package(authored)
    _payload, preview = submission._card(authored, SimpleNamespace(proposal_id="p"), package, "r" * 64, "", [])
    assert preview["provenance"].startswith("owner-asserted, not verified")


@pytest.mark.asyncio
async def test_the_install_body_bounds_descriptor_and_provenance(hub, monkeypatch):
    monkeypatch.setattr(web, "USER_TOKEN", "u")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "a")
    monkeypatch.setattr(web, "orch", hub.orch)
    app = FastAPI()
    app.include_router(plugins.router)
    headers = {"X-User-Token": "u", "X-Admin-Token": "a"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app, client=("198.51.100.2", 1)),
                                 base_url="http://test") as client:
        big = await client.post("/api/plugins/extensions/install", headers=headers, json={
            "manifest": {**DESCRIPTOR, "pad": "x" * 70000}, "source": SOURCE, "test": TEST})
        assert big.status_code == 422
        chatty = await client.post("/api/plugins/extensions/install", headers=headers, json={
            "manifest": DESCRIPTOR, "source": SOURCE, "test": TEST, "provenance": {"kind": "directory", "x": "y" * 2000}})
        assert chatty.status_code == 422
    assert hub.tasks == []
